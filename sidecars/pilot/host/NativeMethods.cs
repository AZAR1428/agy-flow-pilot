using System;
using System.Collections.Generic;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace AgyFlowPilot
{
    internal static class NativeMethods
    {
        public const int GWL_STYLE = -16;
        public const int GWL_EXSTYLE = -20;
        public const long WS_POPUP = 0x80000000L;
        public const int WS_EX_TOPMOST = 0x00000008;
        public const int WS_EX_TRANSPARENT = 0x00000020;
        public const int WS_EX_TOOLWINDOW = 0x00000080;
        public const int WS_EX_LAYERED = 0x00080000;
        public const int WS_EX_NOREDIRECTIONBITMAP = 0x00200000;
        public const int WS_EX_NOACTIVATE = 0x08000000;
        public const uint GW_HWNDPREV = 3;
        public const uint GW_OWNER = 4;
        public const int QUNS_BUSY = 2;
        public const int QUNS_RUNNING_D3D_FULL_SCREEN = 3;
        public const int QUNS_PRESENTATION_MODE = 4;
        public const uint EVENT_SYSTEM_FOREGROUND = 0x0003;
        public const uint WINEVENT_OUTOFCONTEXT = 0x0000;
        public const uint WINEVENT_SKIPOWNPROCESS = 0x0002;

        public const int WM_MOVE = 0x0003;
        public const int WM_SIZE = 0x0005;
        public const int WM_SETTINGCHANGE = 0x001A;
        public const int WM_MOUSEACTIVATE = 0x0021;
        public const int WM_GETMINMAXINFO = 0x0024;
        public const int WM_WINDOWPOSCHANGED = 0x0047;
        public const int WM_DISPLAYCHANGE = 0x007E;
        public const int WM_NCLBUTTONDOWN = 0x00A1;
        public const int WM_SYSCOMMAND = 0x0112;
        public const int WM_MOVING = 0x0216;
        public const int WM_POWERBROADCAST = 0x0218;
        public const int WM_ENTERSIZEMOVE = 0x0231;
        public const int WM_EXITSIZEMOVE = 0x0232;
        public const int WM_DPICHANGED = 0x02E0;
        public const int WM_DWMCOMPOSITIONCHANGED = 0x031E;

        public const int MA_NOACTIVATE = 3;
        public const int SW_HIDE = 0;
        public const int SW_SHOWNOACTIVATE = 4;
        public const int SW_SHOW = 5;
        public const int SW_SHOWNA = 8;
        public const int SW_RESTORE = 9;

        public const uint ASFW_ANY = 0xFFFFFFFF;
        public const uint TH32CS_SNAPPROCESS = 0x00000002;

        public const uint ULW_ALPHA = 0x00000002;
        public const byte AC_SRC_OVER = 0x00;
        public const byte AC_SRC_ALPHA = 0x01;

        public const int SC_MINIMIZE = 0xF020;
        public const int SC_MAXIMIZE = 0xF030;
        public const int SC_CLOSE = 0xF060;

        public const int SPI_SETWORKAREA = 0x002F;
        public const int PBT_APMRESUMESUSPEND = 0x0007;
        public const int PBT_APMRESUMEAUTOMATIC = 0x0012;

        public const int HTCAPTION = 0x0002;
        public const int HTLEFT = 10;
        public const int HTRIGHT = 11;
        public const int HTTOP = 12;
        public const int HTTOPLEFT = 13;
        public const int HTTOPRIGHT = 14;
        public const int HTBOTTOM = 15;
        public const int HTBOTTOMLEFT = 16;
        public const int HTBOTTOMRIGHT = 17;

        public static readonly IntPtr HWND_TOP = IntPtr.Zero;
        public static readonly IntPtr HWND_TOPMOST = new IntPtr(-1);
        public static readonly IntPtr HWND_NOTOPMOST = new IntPtr(-2);

        public const uint SWP_NOSIZE = 0x0001;
        public const uint SWP_NOMOVE = 0x0002;
        public const uint SWP_NOZORDER = 0x0004;
        public const uint SWP_NOREDRAW = 0x0008;
        public const uint SWP_NOACTIVATE = 0x0010;
        public const uint SWP_FRAMECHANGED = 0x0020;
        public const uint SWP_SHOWWINDOW = 0x0040;
        public const uint SWP_NOOWNERZORDER = 0x0200;
        public const int GWLP_HWNDPARENT = -8;
        public const int DWMWA_CLOAKED = 14;

        public const uint MONITOR_DEFAULTTOPRIMARY = 0x00000001;
        public const uint MONITOR_DEFAULTTONEAREST = 0x00000002;

        public const uint SYNCHRONIZE = 0x00100000;
        public const uint INFINITE = 0xFFFFFFFF;
        public const uint WAIT_OBJECT_0 = 0x00000000;
        public const uint WAIT_ABANDONED = 0x00000080;
        public const uint WAIT_TIMEOUT = 0x00000102;

        public const int STD_INPUT_HANDLE = -10;
        public const uint FILE_TYPE_DISK = 0x0001;
        public const uint FILE_TYPE_PIPE = 0x0003;

        [StructLayout(LayoutKind.Sequential)]
        public struct POINT { public int X; public int Y; }

        [StructLayout(LayoutKind.Sequential)]
        public struct SIZE { public int cx; public int cy; }

        [StructLayout(LayoutKind.Sequential, Pack = 1)]
        public struct BLENDFUNCTION
        {
            public byte BlendOp;
            public byte BlendFlags;
            public byte SourceConstantAlpha;
            public byte AlphaFormat;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct MINMAXINFO
        {
            public POINT ptReserved;
            public POINT ptMaxSize;
            public POINT ptMaxPosition;
            public POINT ptMinTrackSize;
            public POINT ptMaxTrackSize;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct RECT
        {
            public int Left;
            public int Top;
            public int Right;
            public int Bottom;
            public int Width { get { return Right - Left; } }
            public int Height { get { return Bottom - Top; } }
        }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
        public struct MONITORINFO
        {
            public int cbSize;
            public RECT rcMonitor;
            public RECT rcWork;
            public uint dwFlags;
        }

        public struct MonitorDisplayInfo
        {
            public IntPtr Handle;
            public RECT MonitorRect;
            public RECT WorkRect;
            public uint Dpi;
            public bool IsPrimary;
        }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        public struct PROCESSENTRY32W
        {
            public uint dwSize;
            public uint cntUsage;
            public uint th32ProcessID;
            public IntPtr th32DefaultHeapID;
            public uint th32ModuleID;
            public uint cntThreads;
            public uint th32ParentProcessID;
            public int pcPriClassBase;
            public uint dwFlags;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
            public string szExeFile;
        }

        public delegate bool MonitorEnumProc(IntPtr hMonitor, IntPtr hdcMonitor, ref RECT lprcMonitor, IntPtr dwData);
        public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
        public delegate void WinEventDelegate(
            IntPtr hWinEventHook, uint eventType, IntPtr hwnd, int idObject, int idChild, uint dwEventThread, uint dwmsEventTime);

        [DllImport("user32.dll", SetLastError = true)]
        public static extern bool SetProcessDpiAwarenessContext(IntPtr dpiFlag);
        [DllImport("shcore.dll", SetLastError = true)]
        public static extern int SetProcessDpiAwareness(int awareness);
        [DllImport("user32.dll", SetLastError = true)]
        public static extern bool SetProcessDPIAware();
        [DllImport("user32.dll")]
        public static extern uint GetDpiForWindow(IntPtr hwnd);
        [DllImport("user32.dll")]
        public static extern uint GetDpiForSystem();
        [DllImport("shcore.dll")]
        public static extern int GetDpiForMonitor(IntPtr hmonitor, int dpiType, out uint dpiX, out uint dpiY);
        [DllImport("user32.dll", SetLastError = true)]
        public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
        [DllImport("user32.dll", EntryPoint = "GetWindowLongW", SetLastError = true)]
        private static extern int GetWindowLong32(IntPtr hWnd, int nIndex);
        [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW", SetLastError = true)]
        private static extern IntPtr GetWindowLongPtr64(IntPtr hWnd, int nIndex);
        [DllImport("user32.dll", EntryPoint = "SetWindowLongW", SetLastError = true)]
        private static extern int SetWindowLong32(IntPtr hWnd, int nIndex, int dwNewLong);
        [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW", SetLastError = true)]
        private static extern IntPtr SetWindowLongPtr64(IntPtr hWnd, int nIndex, IntPtr dwNewLong);
        [DllImport("user32.dll", SetLastError = true)]
        public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
        [DllImport("user32.dll")]
        public static extern bool IsWindow(IntPtr hWnd);
        [DllImport("user32.dll")]
        public static extern bool IsWindowVisible(IntPtr hWnd);
        [DllImport("user32.dll")]
        public static extern bool IsIconic(IntPtr hWnd);
        [DllImport("user32.dll")]
        public static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);
        [DllImport("user32.dll")]
        public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        public static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);
        [DllImport("user32.dll", EntryPoint = "GetWindowTextLengthW")]
        public static extern int GetWindowTextLength(IntPtr hWnd);
        [DllImport("user32.dll", EntryPoint = "GetWindowTextW", CharSet = CharSet.Unicode)]
        public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
        [DllImport("user32.dll")]
        public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
        [DllImport("user32.dll")]
        public static extern bool SetForegroundWindow(IntPtr hWnd);
        [DllImport("user32.dll")]
        public static extern bool AllowSetForegroundWindow(uint dwProcessId);
        [DllImport("user32.dll")]
        public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
        [DllImport("user32.dll")]
        public static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")]
        public static extern bool BringWindowToTop(IntPtr hWnd);
        [DllImport("kernel32.dll")]
        public static extern uint GetCurrentThreadId();
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr CreateToolhelp32Snapshot(uint dwFlags, uint th32ProcessID);
        [DllImport("kernel32.dll", EntryPoint = "Process32FirstW", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern bool Process32First(IntPtr hSnapshot, ref PROCESSENTRY32W lppe);
        [DllImport("kernel32.dll", EntryPoint = "Process32NextW", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern bool Process32Next(IntPtr hSnapshot, ref PROCESSENTRY32W lppe);
        [DllImport("shell32.dll")]
        public static extern int SHQueryUserNotificationState(out int pquns);
        [DllImport("user32.dll")]
        public static extern IntPtr SetWinEventHook(
            uint eventMin, uint eventMax, IntPtr hmodWinEventProc, WinEventDelegate lpfnWinEventProc,
            uint idProcess, uint idThread, uint dwFlags);
        [DllImport("user32.dll")]
        public static extern bool UnhookWinEvent(IntPtr hWinEventHook);
        [DllImport("user32.dll")]
        public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
        [DllImport("user32.dll", SetLastError = true)]
        public static extern bool UpdateLayeredWindow(
            IntPtr hwnd, IntPtr hdcDst, ref POINT pptDst, ref SIZE psize,
            IntPtr hdcSrc, ref POINT pptSrc, uint crKey, ref BLENDFUNCTION pblend, uint dwFlags);
        [DllImport("user32.dll")]
        public static extern IntPtr GetDC(IntPtr hWnd);
        [DllImport("user32.dll")]
        public static extern int ReleaseDC(IntPtr hWnd, IntPtr hDC);
        [DllImport("gdi32.dll")]
        public static extern IntPtr CreateCompatibleDC(IntPtr hDC);
        [DllImport("gdi32.dll")]
        public static extern bool DeleteDC(IntPtr hDC);
        [DllImport("gdi32.dll")]
        public static extern IntPtr SelectObject(IntPtr hDC, IntPtr hGdiObj);
        [DllImport("user32.dll")]
        public static extern bool ReleaseCapture();
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        public static extern IntPtr SendMessage(IntPtr hWnd, int Msg, IntPtr wParam, IntPtr lParam);
        [DllImport("user32.dll")]
        public static extern bool EnumDisplayMonitors(IntPtr hdc, IntPtr lprcClip, MonitorEnumProc lpfnEnum, IntPtr dwData);
        [DllImport("user32.dll")]
        public static extern IntPtr MonitorFromWindow(IntPtr hwnd, uint dwFlags);
        [DllImport("user32.dll")]
        public static extern IntPtr MonitorFromPoint(POINT pt, uint dwFlags);
        [DllImport("user32.dll")]
        public static extern bool GetCursorPos(out POINT lpPoint);
        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        public static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO lpmi);
        [DllImport("user32.dll")]
        public static extern int SetWindowRgn(IntPtr hWnd, IntPtr hRgn, bool bRedraw);
        [DllImport("gdi32.dll")]
        public static extern IntPtr CreateRoundRectRgn(int nLeft, int nTop, int nRight, int nBottom, int nWidthEllipse, int nHeightEllipse);
        [DllImport("gdi32.dll")]
        public static extern bool DeleteObject(IntPtr hObject);
        [DllImport("dwmapi.dll")]
        public static extern int DwmIsCompositionEnabled(out bool enabled);
        [DllImport("dwmapi.dll")]
        public static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out int pvAttribute, int cbAttribute);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr CreateMutexW(IntPtr lpMutexAttributes, bool bInitialOwner, string lpName);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool ReleaseMutex(IntPtr hMutex);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr CreateEventW(IntPtr lpEventAttributes, bool bManualReset, bool bInitialState, string lpName);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool SetEvent(IntPtr hEvent);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr OpenProcess(uint dwDesiredAccess, bool bInheritHandle, uint dwProcessId);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern uint WaitForSingleObject(IntPtr hHandle, uint dwMilliseconds);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern uint WaitForMultipleObjects(uint nCount, IntPtr[] lpHandles, bool bWaitAll, uint dwMilliseconds);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool CloseHandle(IntPtr hObject);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr GetStdHandle(int nStdHandle);
        [DllImport("kernel32.dll")]
        public static extern uint GetFileType(IntPtr hFile);

        public static long GetWindowStyle(IntPtr hWnd)
        {
            if (hWnd == IntPtr.Zero) return 0L;
            try
            {
                if (IntPtr.Size == 8) return GetWindowLongPtr64(hWnd, GWL_STYLE).ToInt64();
                return (long)GetWindowLong32(hWnd, GWL_STYLE);
            }
            catch { return 0L; }
        }

        public static long GetWindowExStyle(IntPtr hWnd)
        {
            if (hWnd == IntPtr.Zero) return 0L;
            try
            {
                if (IntPtr.Size == 8) return GetWindowLongPtr64(hWnd, GWL_EXSTYLE).ToInt64();
                return (long)GetWindowLong32(hWnd, GWL_EXSTYLE);
            }
            catch { return 0L; }
        }

        public static bool DetachHiddenOwnerWindow(IntPtr hWnd)
        {
            if (hWnd == IntPtr.Zero) return false;
            try
            {
                IntPtr owner = (IntPtr.Size == 8)
                    ? GetWindowLongPtr64(hWnd, GWLP_HWNDPARENT)
                    : new IntPtr(GetWindowLong32(hWnd, GWLP_HWNDPARENT));
                if (owner == IntPtr.Zero) return false;
                if (IntPtr.Size == 8)
                    SetWindowLongPtr64(hWnd, GWLP_HWNDPARENT, IntPtr.Zero);
                else
                    SetWindowLong32(hWnd, GWLP_HWNDPARENT, 0);
                return true;
            }
            catch { return false; }
        }

        public static bool IsUserInFullscreenOrPresentation()
        {
            try
            {
                int quns;
                if (SHQueryUserNotificationState(out quns) == 0)
                {
                    return quns == QUNS_BUSY
                        || quns == QUNS_RUNNING_D3D_FULL_SCREEN
                        || quns == QUNS_PRESENTATION_MODE;
                }
            }
            catch { }
            return false;
        }

        public static bool HasTopMostExStyle(IntPtr hWnd)
        {
            return (GetWindowExStyle(hWnd) & WS_EX_TOPMOST) != 0;
        }

        public static bool IsWindowCloaked(IntPtr hWnd)
        {
            if (hWnd == IntPtr.Zero) return false;
            try
            {
                int cloaked = 0;
                int hr = DwmGetWindowAttribute(hWnd, DWMWA_CLOAKED, out cloaked, Marshal.SizeOf(typeof(int)));
                return hr == 0 && cloaked != 0;
            }
            catch { return false; }
        }

        public static bool ForceReassertTopMost(IntPtr hWnd, bool alreadyHasTopMostStyle)
        {
            if (hWnd == IntPtr.Zero) return false;
            const uint baseFlags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER;
            if (alreadyHasTopMostStyle)
            {
                SetWindowPos(hWnd, HWND_NOTOPMOST, 0, 0, 0, 0, baseFlags | SWP_NOREDRAW);
            }
            bool ok = SetWindowPos(hWnd, HWND_TOPMOST, 0, 0, 0, 0, baseFlags);
            if (ok)
            {
                SetWindowPos(hWnd, HWND_TOP, 0, 0, 0, 0, baseFlags);
            }
            return ok;
        }

        private static bool IsSystemOrTransientYieldClass(string className)
        {
            if (string.IsNullOrEmpty(className)) return false;
            if (string.Equals(className, "#32768", StringComparison.Ordinal)
                || string.Equals(className, "tooltips_class32", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "ComboLBox", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "DropDown", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "SysShadow", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "IME", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "MSCTFIME UI", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "Windows.UI.Core.CoreWindow", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "Shell_TrayWnd", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "Shell_SecondaryTrayWnd", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "NotifyIconOverflowWindow", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "TaskListThumbnailWnd", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "MultitaskingViewFrame", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "XamlExplorerHostIslandWindow", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "ForegroundStaging", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "NativeHWNDHost", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "ScreenClippingHost", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "SnippingTool", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "Snipaste", StringComparison.OrdinalIgnoreCase)
                || string.Equals(className, "PixPin", StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
            if (className.IndexOf("Screenshot", StringComparison.OrdinalIgnoreCase) >= 0
                || className.IndexOf("ScreenCapture", StringComparison.OrdinalIgnoreCase) >= 0
                || className.IndexOf("ScreenClip", StringComparison.OrdinalIgnoreCase) >= 0
                || className.IndexOf("Snipping", StringComparison.OrdinalIgnoreCase) >= 0
                || className.IndexOf("TrayWnd", StringComparison.OrdinalIgnoreCase) >= 0
                || className.IndexOf("SysShadow", StringComparison.OrdinalIgnoreCase) >= 0
                || className.IndexOf("PopupMenu", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                return true;
            }
            return false;
        }

        internal static bool ShouldTreatHigherWindowAsOccluder(
            bool isVisible,
            bool isIconic,
            uint otherPid,
            uint ownPid,
            long otherExStyle,
            string className,
            RECT myRect,
            RECT otherRect,
            long otherStyle = 0L,
            bool hasOwner = false,
            bool hasTitle = true,
            bool coversMonitorFullscreen = false)
        {
            if (!isVisible || isIconic) return false;
            if (ownPid != 0 && otherPid == ownPid) return false;
            if ((otherExStyle & WS_EX_TRANSPARENT) != 0) return false;
            if (myRect.Width <= 0 || myRect.Height <= 0 || otherRect.Width <= 0 || otherRect.Height <= 0) return false;
            if (IsSystemOrTransientYieldClass(className)) return false;

            bool isTopMost = (otherExStyle & WS_EX_TOPMOST) != 0;
            if (isTopMost)
            {
                if (coversMonitorFullscreen) return false;
                if ((otherExStyle & WS_EX_NOACTIVATE) != 0 && (otherExStyle & WS_EX_TOOLWINDOW) != 0) return false;
                bool isPopup = (otherStyle & WS_POPUP) != 0;
                if (isPopup && (hasOwner || !hasTitle))
                {
                    if ((otherExStyle & WS_EX_TOOLWINDOW) != 0
                        || (otherExStyle & WS_EX_NOACTIVATE) != 0
                        || (!string.IsNullOrEmpty(className) && (
                            className.StartsWith("Chrome_WidgetWin", StringComparison.OrdinalIgnoreCase)
                            || className.IndexOf("Popup", StringComparison.OrdinalIgnoreCase) >= 0
                            || className.IndexOf("DropShadow", StringComparison.OrdinalIgnoreCase) >= 0)))
                    {
                        return false;
                    }
                }
            }

            return myRect.Left < otherRect.Right
                && myRect.Right > otherRect.Left
                && myRect.Top < otherRect.Bottom
                && myRect.Bottom > otherRect.Top;
        }

        private static bool DoesRectCoverMonitor(IntPtr hWnd, RECT rect)
        {
            try
            {
                IntPtr hMon = MonitorFromWindow(hWnd, MONITOR_DEFAULTTONEAREST);
                if (hMon == IntPtr.Zero) return false;
                MONITORINFO mi = new MONITORINFO();
                mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
                if (!GetMonitorInfo(hMon, ref mi)) return false;
                int monW = mi.rcMonitor.Width;
                int monH = mi.rcMonitor.Height;
                if (monW <= 0 || monH <= 0) return false;
                return rect.Width >= (int)(monW * 0.92) && rect.Height >= (int)(monH * 0.92);
            }
            catch { return false; }
        }

        public static bool IsOccludedBySolidHigherWindow(
            IntPtr hWnd, uint ownPid, out IntPtr occluderHwnd, out string occluderClass, out uint occluderPid, out long occluderExStyle)
        {
            occluderHwnd = IntPtr.Zero;
            occluderClass = string.Empty;
            occluderPid = 0;
            occluderExStyle = 0;
            if (hWnd == IntPtr.Zero) return false;
            RECT myRect;
            if (!GetWindowRect(hWnd, out myRect) || myRect.Width <= 0 || myRect.Height <= 0) return false;

            IntPtr cur = GetWindow(hWnd, GW_HWNDPREV);
            StringBuilder clsBuf = new StringBuilder(96);
            int totalSteps = 0;
            while (cur != IntPtr.Zero && totalSteps < 2048)
            {
                totalSteps++;
                if (IsWindowVisible(cur) && !IsIconic(cur) && !IsWindowCloaked(cur))
                {
                    uint pid;
                    GetWindowThreadProcessId(cur, out pid);
                    if (ownPid == 0 || pid != ownPid)
                    {
                        long exStyle = GetWindowExStyle(cur);
                        if ((exStyle & WS_EX_TRANSPARENT) == 0)
                        {
                            RECT otherRect;
                            if (GetWindowRect(cur, out otherRect)
                                && myRect.Left < otherRect.Right
                                && myRect.Right > otherRect.Left
                                && myRect.Top < otherRect.Bottom
                                && myRect.Bottom > otherRect.Top)
                            {
                                clsBuf.Length = 0;
                                string cls = GetClassName(cur, clsBuf, clsBuf.Capacity) > 0 ? clsBuf.ToString() : string.Empty;
                                long style = GetWindowStyle(cur);
                                bool hasOwner = GetWindow(cur, GW_OWNER) != IntPtr.Zero;
                                bool hasTitle = GetWindowTextLength(cur) > 0;
                                bool coversMon = ((exStyle & WS_EX_TOPMOST) != 0) && DoesRectCoverMonitor(cur, otherRect);
                                if (ShouldTreatHigherWindowAsOccluder(
                                    true, false, pid, ownPid, exStyle, cls, myRect, otherRect,
                                    style, hasOwner, hasTitle, coversMon))
                                {
                                    occluderHwnd = cur;
                                    occluderClass = cls;
                                    occluderPid = pid;
                                    occluderExStyle = exStyle;
                                    return true;
                                }
                            }
                        }
                    }
                }
                cur = GetWindow(cur, GW_HWNDPREV);
            }
            return false;
        }

        public static bool HasRedirectedStdinPipe()
        {
            try
            {
                IntPtr hIn = GetStdHandle(STD_INPUT_HANDLE);
                if (hIn == IntPtr.Zero || hIn == new IntPtr(-1)) return false;
                uint ft = GetFileType(hIn);
                return ft == FILE_TYPE_PIPE || ft == FILE_TYPE_DISK;
            }
            catch { return false; }
        }

        public static void EnablePerMonitorDpiV2()
        {
            try { if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return; } catch { }
            try { if (SetProcessDpiAwareness(2) == 0) return; } catch { }
            try { SetProcessDPIAware(); } catch { }
        }

        public static bool IsDwmActive()
        {
            try { bool en = false; return DwmIsCompositionEnabled(out en) == 0 && en; }
            catch { return false; }
        }

        public static uint GetSafeDpiForWindow(IntPtr hwnd)
        {
            if (hwnd != IntPtr.Zero)
            {
                try
                {
                    uint wdpi = GetDpiForWindow(hwnd);
                    if (wdpi >= 72 && wdpi <= 576) return wdpi;
                }
                catch { }
            }
            return GetSafeSystemDpi();
        }

        public static uint GetSafeDpiForMonitor(IntPtr hMon)
        {
            if (hMon != IntPtr.Zero)
            {
                try
                {
                    uint dx = 96, dy = 96;
                    if (GetDpiForMonitor(hMon, 0, out dx, out dy) == 0 && dx >= 72 && dx <= 576) return dx;
                }
                catch { }
            }
            return GetSafeSystemDpi();
        }

        public static uint GetSafeSystemDpi()
        {
            try
            {
                uint sdpi = GetDpiForSystem();
                if (sdpi >= 72 && sdpi <= 576) return sdpi;
            }
            catch { }
            return 96;
        }

        public static RECT GetWorkAreaForWindow(IntPtr hwnd)
        {
            return GetWorkAreaFromMonitor(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST));
        }

        public static RECT GetWorkAreaForPoint(int x, int y)
        {
            return GetWorkAreaFromMonitor(MonitorFromPoint(new POINT { X = x, Y = y }, MONITOR_DEFAULTTONEAREST));
        }

        public static RECT GetPrimaryWorkArea(out uint dpi)
        {
            IntPtr hMon = MonitorFromPoint(new POINT { X = 0, Y = 0 }, MONITOR_DEFAULTTOPRIMARY);
            dpi = GetSafeDpiForMonitor(hMon);
            return GetWorkAreaFromMonitor(hMon);
        }

        public static bool TryGetMonitorDisplayInfo(IntPtr hMon, out MonitorDisplayInfo info)
        {
            info = new MonitorDisplayInfo();
            if (hMon == IntPtr.Zero) return false;
            try
            {
                MONITORINFO mi = new MONITORINFO();
                mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
                if (GetMonitorInfo(hMon, ref mi) && mi.rcMonitor.Width > 0 && mi.rcMonitor.Height > 0)
                {
                    info.Handle = hMon;
                    info.MonitorRect = mi.rcMonitor;
                    info.WorkRect = (mi.rcWork.Width > 0 && mi.rcWork.Height > 0) ? mi.rcWork : mi.rcMonitor;
                    info.Dpi = GetSafeDpiForMonitor(hMon);
                    info.IsPrimary = (mi.dwFlags & 1u) != 0;
                    return true;
                }
            }
            catch { }
            return false;
        }

        public static MonitorDisplayInfo[] GetAllMonitors()
        {
            List<MonitorDisplayInfo> list = new List<MonitorDisplayInfo>();
            try
            {
                EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, delegate(IntPtr hMon, IntPtr hdc, ref RECT clipRect, IntPtr data)
                {
                    MonitorDisplayInfo info;
                    if (TryGetMonitorDisplayInfo(hMon, out info))
                        list.Add(info);
                    return true;
                }, IntPtr.Zero);
            }
            catch { }

            if (list.Count == 0)
            {
                uint primaryDpi;
                RECT fbWork = GetPrimaryWorkArea(out primaryDpi);
                Rectangle fbBounds = Screen.PrimaryScreen != null
                    ? Screen.PrimaryScreen.Bounds
                    : new Rectangle(fbWork.Left, fbWork.Top, fbWork.Width, fbWork.Height);
                RECT fbMon = new RECT
                {
                    Left = fbBounds.Left,
                    Top = fbBounds.Top,
                    Right = fbBounds.Right,
                    Bottom = fbBounds.Bottom
                };
                list.Add(new MonitorDisplayInfo
                {
                    Handle = IntPtr.Zero,
                    MonitorRect = (fbMon.Width > 0 && fbMon.Height > 0) ? fbMon : fbWork,
                    WorkRect = fbWork,
                    Dpi = primaryDpi,
                    IsPrimary = true
                });
            }
            return list.ToArray();
        }

        public static MonitorDisplayInfo GetCursorOrPrimaryMonitorInfo()
        {
            try
            {
                POINT curPt;
                if (GetCursorPos(out curPt))
                {
                    IntPtr hMon = MonitorFromPoint(curPt, MONITOR_DEFAULTTONEAREST);
                    MonitorDisplayInfo curInfo;
                    if (TryGetMonitorDisplayInfo(hMon, out curInfo))
                        return curInfo;
                }
            }
            catch { }

            IntPtr hPri = MonitorFromPoint(new POINT { X = 0, Y = 0 }, MONITOR_DEFAULTTOPRIMARY);
            MonitorDisplayInfo priInfo;
            if (TryGetMonitorDisplayInfo(hPri, out priInfo))
                return priInfo;

            uint dpi;
            RECT work = GetPrimaryWorkArea(out dpi);
            return new MonitorDisplayInfo
            {
                Handle = IntPtr.Zero,
                MonitorRect = work,
                WorkRect = work,
                Dpi = dpi,
                IsPrimary = true
            };
        }

        public static RECT GetCursorOrPrimaryWorkArea(out uint dpi)
        {
            MonitorDisplayInfo info = GetCursorOrPrimaryMonitorInfo();
            dpi = info.Dpi >= 72 ? info.Dpi : GetSafeSystemDpi();
            return info.WorkRect;
        }

        private static RECT GetWorkAreaFromMonitor(IntPtr hMon)
        {
            if (hMon != IntPtr.Zero)
            {
                MONITORINFO mi = new MONITORINFO();
                mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
                if (GetMonitorInfo(hMon, ref mi) && mi.rcWork.Width > 0 && mi.rcWork.Height > 0)
                    return mi.rcWork;
            }
            Rectangle fb = Screen.PrimaryScreen != null ? Screen.PrimaryScreen.WorkingArea : new Rectangle(0, 0, 1920, 1040);
            return new RECT { Left = fb.Left, Top = fb.Top, Right = fb.Right, Bottom = fb.Bottom };
        }
    }
}
