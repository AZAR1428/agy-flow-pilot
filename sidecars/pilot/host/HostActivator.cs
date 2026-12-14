using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

namespace AgyFlowPilot
{
    internal static class HostActivator
    {
        private const int MinHostWindowWidth = 200;
        private const int MinHostWindowHeight = 150;

        private struct ProcessNode
        {
            public uint ParentPid;
            public string ExeName;
        }

        private struct CandidateWindow
        {
            public IntPtr Handle;
            public int Priority;
            public bool IsChromeWidget;
            public bool IsIconic;
            public long Area;
        }

        public static bool ActivateAntigravityWindow(int parentPidHint)
        {
            try
            {
                IntPtr targetHwnd = FindBestAntigravityWindow(parentPidHint);
                if (targetHwnd != IntPtr.Zero && NativeMethods.IsWindow(targetHwnd))
                {
                    return BringWindowToForeground(targetHwnd);
                }
            }
            catch { }

            return TryLaunchUriFallback();
        }

        internal static bool IsAntigravityProcessName(string exeName)
        {
            if (string.IsNullOrWhiteSpace(exeName)) return false;
            string clean = exeName.Trim();
            if (clean.EndsWith(".exe", StringComparison.OrdinalIgnoreCase))
            {
                clean = clean.Substring(0, clean.Length - 4);
            }
            if (clean.IndexOf("flowpilot", StringComparison.OrdinalIgnoreCase) >= 0) return false;
            return string.Equals(clean, "antigravity", StringComparison.OrdinalIgnoreCase)
                || clean.StartsWith("antigravity", StringComparison.OrdinalIgnoreCase);
        }

        internal static bool IsFlowPilotProcessName(string exeName)
        {
            if (string.IsNullOrWhiteSpace(exeName)) return false;
            return exeName.IndexOf("flowpilothost", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        internal static bool IsCandidateHostWindow(
            bool isVisible,
            bool isCloaked,
            bool isIconic,
            uint windowPid,
            uint ownPid,
            string exeName,
            bool isAncestorPid,
            string className,
            long exStyle,
            bool hasOwner,
            string windowTitle,
            NativeMethods.RECT rect,
            out int priority)
        {
            priority = 0;
            if (!isVisible || isCloaked) return false;
            if (windowPid == 0 || (ownPid != 0 && windowPid == ownPid)) return false;
            if (IsFlowPilotProcessName(exeName)) return false;
            if (hasOwner) return false;
            if ((exStyle & NativeMethods.WS_EX_TOOLWINDOW) != 0) return false;
            if ((exStyle & NativeMethods.WS_EX_NOACTIVATE) != 0) return false;
            if (string.IsNullOrWhiteSpace(windowTitle)) return false;
            if (!isIconic && (rect.Width < MinHostWindowWidth || rect.Height < MinHostWindowHeight)) return false;

            bool isAgy = IsAntigravityProcessName(exeName);
            bool isChrome = !string.IsNullOrEmpty(className)
                && className.StartsWith("Chrome_WidgetWin", StringComparison.OrdinalIgnoreCase);

            if (isAgy && isAncestorPid)
            {
                priority = 3;
                return true;
            }
            if (isAgy)
            {
                priority = 2;
                return true;
            }
            if (isAncestorPid && isChrome)
            {
                priority = 1;
                return true;
            }
            return false;
        }

        private static Dictionary<uint, ProcessNode> BuildProcessSnapshotMap()
        {
            Dictionary<uint, ProcessNode> map = new Dictionary<uint, ProcessNode>();
            IntPtr hSnap = NativeMethods.CreateToolhelp32Snapshot(NativeMethods.TH32CS_SNAPPROCESS, 0);
            if (hSnap == IntPtr.Zero || hSnap == new IntPtr(-1)) return map;
            try
            {
                NativeMethods.PROCESSENTRY32W pe = new NativeMethods.PROCESSENTRY32W();
                pe.dwSize = (uint)Marshal.SizeOf(typeof(NativeMethods.PROCESSENTRY32W));
                if (NativeMethods.Process32First(hSnap, ref pe))
                {
                    int guard = 0;
                    do
                    {
                        map[pe.th32ProcessID] = new ProcessNode
                        {
                            ParentPid = pe.th32ParentProcessID,
                            ExeName = pe.szExeFile ?? string.Empty
                        };
                        guard++;
                    }
                    while (guard < 32768 && NativeMethods.Process32Next(hSnap, ref pe));
                }
            }
            catch { }
            finally
            {
                NativeMethods.CloseHandle(hSnap);
            }
            return map;
        }

        private static HashSet<uint> CollectAncestorPids(Dictionary<uint, ProcessNode> procMap, uint startPid)
        {
            HashSet<uint> ancestors = new HashSet<uint>();
            uint cur = startPid;
            for (int depth = 0; depth < 16 && cur != 0; depth++)
            {
                if (!ancestors.Add(cur)) break;
                ProcessNode node;
                if (!procMap.TryGetValue(cur, out node)) break;
                if (node.ParentPid == 0 || node.ParentPid == cur) break;
                cur = node.ParentPid;
            }
            return ancestors;
        }

        private static string ResolveProcessName(uint pid, Dictionary<uint, ProcessNode> procMap)
        {
            ProcessNode node;
            if (procMap != null && procMap.TryGetValue(pid, out node) && !string.IsNullOrEmpty(node.ExeName))
            {
                return node.ExeName;
            }
            try
            {
                using (Process p = Process.GetProcessById((int)pid))
                {
                    return p.ProcessName ?? string.Empty;
                }
            }
            catch
            {
                return string.Empty;
            }
        }

        private static IntPtr FindBestAntigravityWindow(int parentPidHint)
        {
            uint ownPid = 0;
            try { ownPid = (uint)Process.GetCurrentProcess().Id; } catch { }

            Dictionary<uint, ProcessNode> procMap = BuildProcessSnapshotMap();
            uint seedPid = parentPidHint > 0 ? (uint)parentPidHint : ownPid;
            HashSet<uint> ancestorPids = CollectAncestorPids(procMap, seedPid);
            if (ownPid != 0 && ownPid != seedPid)
            {
                HashSet<uint> ownAncestors = CollectAncestorPids(procMap, ownPid);
                foreach (uint ap in ownAncestors) ancestorPids.Add(ap);
            }
            ancestorPids.Remove(ownPid);

            CandidateWindow best = new CandidateWindow();
            StringBuilder clsBuf = new StringBuilder(128);
            StringBuilder titleBuf = new StringBuilder(256);

            NativeMethods.EnumWindows(delegate(IntPtr hWnd, IntPtr lParam)
            {
                try
                {
                    if (!NativeMethods.IsWindow(hWnd)) return true;
                    bool visible = NativeMethods.IsWindowVisible(hWnd);
                    if (!visible) return true;
                    if (NativeMethods.IsWindowCloaked(hWnd)) return true;

                    uint pid;
                    NativeMethods.GetWindowThreadProcessId(hWnd, out pid);
                    if (pid == 0 || (ownPid != 0 && pid == ownPid)) return true;

                    string exeName = ResolveProcessName(pid, procMap);
                    bool isAncestor = ancestorPids.Contains(pid);
                    if (!IsAntigravityProcessName(exeName) && !isAncestor) return true;

                    bool iconic = NativeMethods.IsIconic(hWnd);
                    long exStyle = NativeMethods.GetWindowExStyle(hWnd);
                    bool hasOwner = NativeMethods.GetWindow(hWnd, NativeMethods.GW_OWNER) != IntPtr.Zero;

                    NativeMethods.RECT rect;
                    if (!NativeMethods.GetWindowRect(hWnd, out rect))
                    {
                        rect = new NativeMethods.RECT();
                    }

                    clsBuf.Length = 0;
                    string cls = NativeMethods.GetClassName(hWnd, clsBuf, clsBuf.Capacity) > 0
                        ? clsBuf.ToString()
                        : string.Empty;

                    titleBuf.Length = 0;
                    string title = NativeMethods.GetWindowText(hWnd, titleBuf, titleBuf.Capacity) > 0
                        ? titleBuf.ToString()
                        : string.Empty;

                    int priority;
                    if (!IsCandidateHostWindow(
                        visible, false, iconic, pid, ownPid, exeName, isAncestor,
                        cls, exStyle, hasOwner, title, rect, out priority))
                    {
                        return true;
                    }

                    CandidateWindow cand = new CandidateWindow
                    {
                        Handle = hWnd,
                        Priority = priority,
                        IsChromeWidget = cls.StartsWith("Chrome_WidgetWin", StringComparison.OrdinalIgnoreCase),
                        IsIconic = iconic,
                        Area = Math.Max(0L, (long)rect.Width) * Math.Max(0L, (long)rect.Height)
                    };

                    if (IsBetterCandidate(cand, best))
                    {
                        best = cand;
                    }
                }
                catch { }
                return true;
            }, IntPtr.Zero);

            return best.Handle;
        }

        private static bool IsBetterCandidate(CandidateWindow cand, CandidateWindow currentBest)
        {
            if (currentBest.Handle == IntPtr.Zero) return true;
            if (cand.Priority != currentBest.Priority) return cand.Priority > currentBest.Priority;
            if (cand.IsChromeWidget != currentBest.IsChromeWidget) return cand.IsChromeWidget;
            if (cand.IsIconic != currentBest.IsIconic) return !cand.IsIconic;
            return cand.Area > currentBest.Area;
        }

        private static bool BringWindowToForeground(IntPtr targetHwnd)
        {
            if (targetHwnd == IntPtr.Zero || !NativeMethods.IsWindow(targetHwnd)) return false;

            if (NativeMethods.IsIconic(targetHwnd))
            {
                NativeMethods.ShowWindow(targetHwnd, NativeMethods.SW_RESTORE);
            }
            else
            {
                NativeMethods.ShowWindow(targetHwnd, NativeMethods.SW_SHOW);
            }

            uint targetPid;
            uint targetThread = NativeMethods.GetWindowThreadProcessId(targetHwnd, out targetPid);
            if (targetPid != 0)
            {
                try { NativeMethods.AllowSetForegroundWindow(targetPid); } catch { }
            }
            try { NativeMethods.AllowSetForegroundWindow(NativeMethods.ASFW_ANY); } catch { }

            if (NativeMethods.SetForegroundWindow(targetHwnd) && NativeMethods.GetForegroundWindow() == targetHwnd)
            {
                return true;
            }

            uint curThread = NativeMethods.GetCurrentThreadId();
            IntPtr fgHwnd = NativeMethods.GetForegroundWindow();
            uint fgPid;
            uint fgThread = (fgHwnd != IntPtr.Zero) ? NativeMethods.GetWindowThreadProcessId(fgHwnd, out fgPid) : 0u;

            bool attachedFg = false;
            bool attachedTarget = false;
            try
            {
                if (fgThread != 0 && fgThread != curThread)
                {
                    attachedFg = NativeMethods.AttachThreadInput(curThread, fgThread, true);
                }
                if (targetThread != 0 && targetThread != curThread && targetThread != fgThread)
                {
                    attachedTarget = NativeMethods.AttachThreadInput(curThread, targetThread, true);
                }

                NativeMethods.BringWindowToTop(targetHwnd);
                NativeMethods.SetForegroundWindow(targetHwnd);
            }
            finally
            {
                if (attachedTarget)
                {
                    try { NativeMethods.AttachThreadInput(curThread, targetThread, false); } catch { }
                }
                if (attachedFg)
                {
                    try { NativeMethods.AttachThreadInput(curThread, fgThread, false); } catch { }
                }
            }

            return true;
        }

        private static bool TryLaunchUriFallback()
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo("antigravity://");
                psi.UseShellExecute = true;
                Process.Start(psi);
                return true;
            }
            catch
            {
                return false;
            }
        }
    }
}
