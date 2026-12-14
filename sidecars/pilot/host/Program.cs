using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

namespace AgyFlowPilot
{
    internal static class Program
    {
        public const string MutexName = @"Local\AgyFlowPilot_DesktopHud_SingleInstance_v2";
        private static IntPtr _mutexHandle = IntPtr.Zero;

        [STAThread]
        public static int Main(string[] args)
        {
            Environment.SetEnvironmentVariable("WEBVIEW2_DEFAULT_BACKGROUND_COLOR", "00000000");
            NativeMethods.EnablePerMonitorDpiV2();

            HostOptions opts = HostOptions.Parse(args);
#if SELF_TEST
            if (opts.SelfTest) return RunSelfTest(opts);
#endif
            if (!string.IsNullOrEmpty(opts.TargetUrl))
            {
                if (!HostOptions.IsAllowedLoopbackHttpUrl(opts.TargetUrl))
                {
                    HudWindow.LogHostEventStatic(opts.PluginDataDir, "rejected_target_url", "non_loopback_or_invalid");
                    return 2;
                }
                opts.TargetUrl = opts.TargetUrl.Trim();
            }
            else
            {
                if (opts.Port <= 0 || opts.Port > 65535) return 2;
                opts.TargetUrl = string.Format(CultureInfo.InvariantCulture, "http://127.0.0.1:{0}/ui.html?mode=hud", opts.Port);
            }

            if (!AcquireSingleInstanceMutex())
            {
                HudWindow.LogHostEventStatic(opts.PluginDataDir, "mutex_busy",
                    string.Format(CultureInfo.InvariantCulture, "port={0} ppid={1}", opts.Port, opts.ParentPid));
                return 0;
            }

            try
            {
                HudWindow.LogHostEventStatic(opts.PluginDataDir, "startup",
                    string.Format(CultureInfo.InvariantCulture,
                        "version={0} port={1} ppid={2} mode={3} topmost={4} anchor={5}",
                        HudWindow.HostVersion, opts.Port, opts.ParentPid, opts.ViewMode, opts.AlwaysOnTop, opts.AnchorCorner));

                try { Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException); } catch { }
                Application.ThreadException += delegate(object sender, ThreadExceptionEventArgs ev)
                {
                    Exception ex = ev != null ? ev.Exception : null;
                    string detail = ex != null
                        ? string.Format(CultureInfo.InvariantCulture, "ui_thread {0}: {1}", ex.GetType().Name, ex.Message)
                        : "ui_thread unknown";
                    HudWindow.LogHostEventStatic(opts.PluginDataDir, "unhandled_exception", detail);
                };
                AppDomain.CurrentDomain.UnhandledException += delegate(object sender, UnhandledExceptionEventArgs ev)
                {
                    Exception ex = ev != null ? ev.ExceptionObject as Exception : null;
                    bool term = ev != null && ev.IsTerminating;
                    string detail = ex != null
                        ? string.Format(CultureInfo.InvariantCulture, "appdomain terminating={0} {1}: {2}", term, ex.GetType().Name, ex.Message)
                        : string.Format(CultureInfo.InvariantCulture, "appdomain terminating={0} {1}", term, Convert.ToString(ev != null ? ev.ExceptionObject : null, CultureInfo.InvariantCulture));
                    HudWindow.LogHostEventStatic(opts.PluginDataDir, "unhandled_exception", detail);
                };

                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using (HudWindow form = new HudWindow(opts))
                {
                    Application.Run(form);
                }
                return 0;
            }
            catch (Exception ex)
            {
                HudWindow.LogHostEventStatic(opts.PluginDataDir, "unhandled_exception",
                    string.Format(CultureInfo.InvariantCulture, "main {0}: {1}", ex.GetType().Name, ex.Message));
                return 1;
            }
            finally
            {
                ReleaseSingleInstanceMutex();
            }
        }

        private static bool AcquireSingleInstanceMutex()
        {
            IntPtr hMutex = NativeMethods.CreateMutexW(IntPtr.Zero, false, MutexName);
            if (hMutex == IntPtr.Zero) return false;

            uint waitRc = NativeMethods.WaitForSingleObject(hMutex, 1200);
            if (waitRc == NativeMethods.WAIT_OBJECT_0 || waitRc == NativeMethods.WAIT_ABANDONED)
            {
                _mutexHandle = hMutex;
                return true;
            }
            NativeMethods.CloseHandle(hMutex);
            return false;
        }

        private static void ReleaseSingleInstanceMutex()
        {
            IntPtr h = Interlocked.Exchange(ref _mutexHandle, IntPtr.Zero);
            if (h != IntPtr.Zero)
            {
                NativeMethods.ReleaseMutex(h);
                NativeMethods.CloseHandle(h);
            }
        }

        internal static bool IsAllowedLoopbackHttpUrl(string rawUrl)
        {
            return HostOptions.IsAllowedLoopbackHttpUrl(rawUrl);
        }

#if SELF_TEST
        private static bool VerifyEdgeHitTestMappings(out Dictionary<string, int> mapOut)
        {
            mapOut = new Dictionary<string, int>();
            string[] edges = new string[] { "w", "e", "n", "nw", "ne", "s", "sw", "se" };
            int[] expected = new int[] { 10, 11, 12, 13, 14, 15, 16, 17 };
            for (int i = 0; i < edges.Length; i++)
            {
                string norm;
                int actual = HudWindow.MapResizeEdgeToHitTest(edges[i], out norm);
                mapOut[edges[i]] = actual;
                if (actual != expected[i] || norm != edges[i]) return false;
            }
            string invalidNorm;
            return HudWindow.MapResizeEdgeToHitTest("invalid", out invalidNorm) == 0
                && HudWindow.MapResizeEdgeToHitTest(string.Empty, out invalidNorm) == 0;
        }

        private static bool VerifyLockTopAndAnchorLogic()
        {
            NativeMethods.RECT work = new NativeMethods.RECT { Left = 0, Top = 0, Right = 3440, Bottom = 1390 };
            int safeBottom = work.Bottom - HudWindow.BottomWorkMarginPhys;
            if (HudWindow.InferNearestAnchor(2900, 1250, 485, 120, work, 120) != "top-right") return false;
            if (HudWindow.InferNearestAnchor(40, 1250, 485, 120, work, 120) != "top-left") return false;
            if (HudWindow.NormalizeAnchor("bottom-right") != "top-right" || HudWindow.NormalizeAnchor("bottom-left") != "top-left") return false;

            double scale = 1.25;
            int minPhysH = (int)Math.Round(HudWindow.MinStackLogicalHeight * scale);
            NativeMethods.RECT normalOld = new NativeMethods.RECT { Left = 2900, Top = 850, Right = 3385, Bottom = 1200 };
            int? nudgeState = null;
            int outY, reqH = 700;
            HudWindow.ComputeLockedTopVerticalBounds(normalOld, work, scale, true, true, minPhysH, ref nudgeState, out outY, ref reqH);
            if (outY != 850 || reqH != (safeBottom - 850) || nudgeState.HasValue) return false;

            NativeMethods.RECT dockedOld = new NativeMethods.RECT { Left = 2900, Top = 990, Right = 3385, Bottom = safeBottom };
            int? dockedNudge = null;
            int dockedOutY, dockedReqH = 520;
            HudWindow.ComputeLockedTopVerticalBounds(dockedOld, work, scale, true, true, minPhysH, ref dockedNudge, out dockedOutY, ref dockedReqH);
            if (!dockedNudge.HasValue || dockedNudge.Value != 990 || dockedOutY != 900 || dockedReqH != (safeBottom - 900)) return false;

            NativeMethods.RECT afterNudgeOld = new NativeMethods.RECT { Left = 2900, Top = dockedOutY, Right = 3385, Bottom = safeBottom };
            int repeatY, repeatH = 560;
            HudWindow.ComputeLockedTopVerticalBounds(afterNudgeOld, work, scale, true, true, minPhysH, ref dockedNudge, out repeatY, ref repeatH);
            if (repeatY != 900 || repeatH != (safeBottom - 900)) return false;

            int restoredY, restoredH = safeBottom - 990;
            HudWindow.ComputeLockedTopVerticalBounds(afterNudgeOld, work, scale, true, false, minPhysH, ref dockedNudge, out restoredY, ref restoredH);
            if (!(restoredY == 990 && restoredH == (safeBottom - 990) && !dockedNudge.HasValue)) return false;

            NativeMethods.RECT moveOob = new NativeMethods.RECT { Left = -40, Top = 1320, Right = 348, Bottom = 1480 };
            HudWindow.ClampMovingRect(ref moveOob, work);
            return moveOob.Left == 0 && moveOob.Width == 388 && moveOob.Bottom == safeBottom && moveOob.Height == 160;
        }

        private static bool VerifyConfigPreloadLogic()
        {
            HostOptions validStackOpts = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(validStackOpts, "{\"hud\":{\"viewMode\":\"stack\",\"alwaysOnTop\":false,\"anchorCorner\":\"bottom-right\",\"width\":336,\"customHeight\":320,\"x\":2397,\"y\":99,\"positionsByTopology\":{\"1|0,0,1920,1080@96\":{\"left\":1500,\"top\":40,\"dock\":\"right\",\"width\":388,\"height\":240,\"anchorCorner\":\"top-right\"}}}}");
            if (validStackOpts.ViewMode != "stack" || validStackOpts.AlwaysOnTop
                || validStackOpts.AnchorCorner != "top-right" || validStackOpts.SavedStackWidth != 336
                || validStackOpts.SavedCustomHeight != 320 || validStackOpts.InitialLogicalX != 2397 || validStackOpts.InitialLogicalY != 99)
                return false;
            TopologyPosition preloadedTopo;
            if (validStackOpts.PositionsByTopology == null
                || !validStackOpts.PositionsByTopology.TryGetValue("1|0,0,1920,1080@96", out preloadedTopo)
                || preloadedTopo == null || preloadedTopo.Left != 1500 || preloadedTopo.Top != 40
                || preloadedTopo.Dock != "right" || preloadedTopo.Width != 388 || preloadedTopo.Height != 240
                || preloadedTopo.AnchorCorner != "top-right")
                return false;

            HostOptions minBoundOpts = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(minBoundOpts, "{\"hud\":{\"viewMode\":\"pill\",\"anchorCorner\":\"bottom-left\",\"width\":320,\"customHeight\":68}}");
            if (minBoundOpts.ViewMode != "pill" || !minBoundOpts.AlwaysOnTop
                || minBoundOpts.AnchorCorner != "top-left" || minBoundOpts.SavedStackWidth != 320 || minBoundOpts.SavedCustomHeight != 68)
                return false;

            HostOptions maxBoundOpts = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(maxBoundOpts, "{\"hud\":{\"width\":960,\"customHeight\":4096}}");
            if (maxBoundOpts.SavedStackWidth != 960 || maxBoundOpts.SavedCustomHeight != 4096)
                return false;

            HostOptions oobLowOpts = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(oobLowOpts, "{\"hud\":{\"width\":319,\"customHeight\":67}}");
            if (oobLowOpts.SavedStackWidth.HasValue || oobLowOpts.SavedCustomHeight.HasValue)
                return false;

            HostOptions oobHighOpts = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(oobHighOpts, "{\"hud\":{\"width\":961,\"customHeight\":4097}}");
            return !oobHighOpts.SavedStackWidth.HasValue && !oobHighOpts.SavedCustomHeight.HasValue;
        }

        private static bool VerifyWorkAreaAndDpiCeilingLogic()
        {
            NativeMethods.RECT work = new NativeMethods.RECT { Left = 0, Top = 0, Right = 3440, Bottom = 1390 };
            double scale = 1.25;
            int topPhys = 124;
            int availCss = HudWindow.ComputeAvailBelowCssPx(topPhys, work, scale);
            if (availCss != 1006) return false;

            int safeBottom = work.Bottom - HudWindow.BottomWorkMarginPhys;
            for (int cssH = HudWindow.MinStackLogicalHeight; cssH <= availCss; cssH++)
            {
                int physH = (int)Math.Ceiling(cssH * scale - 1e-6);
                if (physH / scale < cssH - 1e-9 || topPhys + physH > safeBottom) return false;
            }
            return true;
        }

        private static bool VerifyCloseGuardLogic()
        {
            if (!HudWindow.ShouldBlockSysCommand(NativeMethods.SC_MINIMIZE, false)) return false;
            if (!HudWindow.ShouldBlockSysCommand(NativeMethods.SC_MINIMIZE, true)) return false;
            if (!HudWindow.ShouldBlockSysCommand(NativeMethods.SC_MAXIMIZE, false)) return false;
            if (!HudWindow.ShouldBlockSysCommand(NativeMethods.SC_MAXIMIZE, true)) return false;
            if (!HudWindow.ShouldBlockSysCommand(NativeMethods.SC_CLOSE, false)) return false;
            if (!HudWindow.ShouldBlockSysCommand(NativeMethods.SC_CLOSE | 0x000F, false)) return false;
            if (HudWindow.ShouldBlockSysCommand(NativeMethods.SC_CLOSE, true)) return false;
            if (HudWindow.ShouldBlockSysCommand(0xF010, false)) return false;

            if (!HudWindow.ShouldCancelFormClosing(false, CloseReason.UserClosing)) return false;
            if (!HudWindow.ShouldCancelFormClosing(false, CloseReason.None)) return false;
            if (!HudWindow.ShouldCancelFormClosing(false, CloseReason.ApplicationExitCall)) return false;
            if (HudWindow.ShouldCancelFormClosing(false, CloseReason.WindowsShutDown)) return false;
            if (HudWindow.ShouldCancelFormClosing(false, CloseReason.TaskManagerClosing)) return false;
            if (HudWindow.ShouldCancelFormClosing(true, CloseReason.UserClosing)) return false;
            if (HudWindow.ShouldCancelFormClosing(true, CloseReason.None)) return false;
            return true;
        }

        private static bool VerifyWorkAreaRecoveryLogic()
        {
            NativeMethods.RECT primaryWork = new NativeMethods.RECT { Left = 0, Top = 0, Right = 1920, Bottom = 1040 };
            int safeBottom = primaryWork.Bottom - HudWindow.BottomWorkMarginPhys;

            NativeMethods.RECT minimizedRect = new NativeMethods.RECT { Left = -32000, Top = -32000, Right = -31840, Bottom = -31972 };
            int rx, ry, rw, rh;
            bool fallback;
            HudWindow.ComputeRecoveredPhysicalRect(minimizedRect, true, primaryWork, primaryWork, 96, 388, 36,
                out rx, out ry, out rw, out rh, out fallback);
            if (!fallback || rw != 388 || rh != 36 || rx != (1920 - 388 - 16) || ry != 16)
                return false;

            NativeMethods.RECT zeroRect = new NativeMethods.RECT { Left = 100, Top = 100, Right = 100, Bottom = 100 };
            HudWindow.ComputeRecoveredPhysicalRect(zeroRect, true, primaryWork, primaryWork, 96, 388, 228,
                out rx, out ry, out rw, out rh, out fallback);
            if (!fallback || rw != 388 || rh != 228 || rx < primaryWork.Left || rx + rw > primaryWork.Right || ry < primaryWork.Top || ry + rh > safeBottom)
                return false;

            NativeMethods.RECT disconnectedRect = new NativeMethods.RECT { Left = 3200, Top = 100, Right = 3588, Bottom = 328 };
            HudWindow.ComputeRecoveredPhysicalRect(disconnectedRect, true, primaryWork, primaryWork, 96, 388, 228,
                out rx, out ry, out rw, out rh, out fallback);
            if (fallback || rx != (1920 - 388) || ry != 100 || rw != 388 || rh != 228)
                return false;

            NativeMethods.RECT offBottomRect = new NativeMethods.RECT { Left = 1200, Top = 1100, Right = 1588, Bottom = 1328 };
            HudWindow.ComputeRecoveredPhysicalRect(offBottomRect, true, primaryWork, primaryWork, 96, 388, 228,
                out rx, out ry, out rw, out rh, out fallback);
            if (fallback || rx != 1200 || ry + rh > safeBottom || ry < primaryWork.Top)
                return false;

            HostOptions poisonedOpts = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(poisonedOpts, "{\"hud\":{\"x\":-32000,\"y\":-32000}}");
            if (poisonedOpts.InitialLogicalX.HasValue || poisonedOpts.InitialLogicalY.HasValue)
                return false;

            HostOptions leftMonOpts = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(leftMonOpts, "{\"hud\":{\"x\":-1200,\"y\":80}}");
            if (leftMonOpts.InitialLogicalX != -1200 || leftMonOpts.InitialLogicalY != 80)
                return false;

            return true;
        }

        private static bool VerifyTopMostOcclusionGuardLogic()
        {
            NativeMethods.RECT hud = new NativeMethods.RECT { Left = 1500, Top = 80, Right = 1888, Bottom = 320 };
            NativeMethods.RECT overlapping = new NativeMethods.RECT { Left = 0, Top = 0, Right = 1920, Bottom = 1080 };
            NativeMethods.RECT smallOverlap = new NativeMethods.RECT { Left = 1480, Top = 60, Right = 1860, Bottom = 360 };
            NativeMethods.RECT disjoint = new NativeMethods.RECT { Left = 0, Top = 0, Right = 1400, Bottom = 1080 };

            bool solidOverlap = NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, 0L, "Chrome_WidgetWin_1", hud, overlapping);
            bool thirdPartyTopMostAsserted = NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, NativeMethods.WS_EX_TOPMOST, "WeChatMainWndForPC", hud, smallOverlap, 0L, false, true, false);
            bool watermarkIgnored = !NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, NativeMethods.WS_EX_TOPMOST | NativeMethods.WS_EX_LAYERED | NativeMethods.WS_EX_TRANSPARENT,
                "WatermarkOverlay", hud, overlapping);
            bool contextMenuIgnored = !NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, NativeMethods.WS_EX_TOPMOST, "#32768", hud, smallOverlap);
            bool startMenuIgnored = !NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, NativeMethods.WS_EX_TOPMOST, "Windows.UI.Core.CoreWindow", hud, overlapping);
            bool taskbarIgnored = !NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, NativeMethods.WS_EX_TOPMOST, "Shell_TrayWnd", hud, overlapping);
            bool altTabIgnored = !NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, NativeMethods.WS_EX_TOPMOST, "MultitaskingViewFrame", hud, overlapping);
            bool snippingIgnored = !NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, NativeMethods.WS_EX_TOPMOST, "ScreenClippingHost", hud, overlapping);
            bool chromePopupIgnored = !NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, NativeMethods.WS_EX_TOPMOST, "Chrome_WidgetWin_1", hud, smallOverlap,
                NativeMethods.WS_POPUP, true, false, false);
            bool fullscreenOverlayIgnored = !NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, NativeMethods.WS_EX_TOPMOST, "FullScreenVideoWnd", hud, overlapping,
                0L, false, true, true);
            bool ownProcessIgnored = !NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 1234u, 1234u, NativeMethods.WS_EX_TOPMOST, "WindowsForms10.Window", hud, overlapping);
            bool disjointIgnored = !NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, 0L, "Chrome_WidgetWin_1", hud, disjoint);
            bool workerWDetected = NativeMethods.ShouldTreatHigherWindowAsOccluder(
                true, false, 9999u, 1234u, 0L, "WorkerW", hud, overlapping);

            return solidOverlap && thirdPartyTopMostAsserted && watermarkIgnored && contextMenuIgnored
                && startMenuIgnored && taskbarIgnored && altTabIgnored && snippingIgnored
                && chromePopupIgnored && fullscreenOverlayIgnored && ownProcessIgnored
                && disjointIgnored && workerWDetected;
        }

        private static bool VerifyLoopbackUrlGuardLogic()
        {
            string[] valid = new string[]
            {
                "http://127.0.0.1:21612/ui.html?mode=hud",
                "http://localhost:8080/ui.html?mode=hud",
                "http://[::1]:8080/ui.html?mode=hud",
                "http://127.0.0.1/",
            };
            foreach (string u in valid)
            {
                if (!HostOptions.IsAllowedLoopbackHttpUrl(u)) return false;
            }
            string[] invalid = new string[]
            {
                "",
                "   ",
                "https://127.0.0.1:21612/ui.html",
                "https://localhost:8080/",
                "http://example.com/ui.html",
                "http://198.51.100.10:8080/ui.html",
                "http://127.0.0.1.evil.com/ui.html",
                "http://127.0.0.1@evil.com/ui.html",
                "http://[::ffff:127.0.0.1]:8080/",
                "file:///C:/Windows/win.ini",
                "javascript:alert(1)",
            };
            foreach (string u in invalid)
            {
                if (HostOptions.IsAllowedLoopbackHttpUrl(u)) return false;
            }
            return true;
        }

        private static bool VerifyMultiMonitorDragAndDpiLogic()
        {
            NativeMethods.MonitorDisplayInfo pri150 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 2160, Bottom = 1440 },
                WorkRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 2160, Bottom = 1380 },
                Dpi = 144,
                IsPrimary = true
            };
            NativeMethods.MonitorDisplayInfo secRight100 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = 2160, Top = 0, Right = 4080, Bottom = 1080 },
                WorkRect = new NativeMethods.RECT { Left = 2160, Top = 0, Right = 4080, Bottom = 1040 },
                Dpi = 96,
                IsPrimary = false
            };
            NativeMethods.MonitorDisplayInfo[] rightDual = new NativeMethods.MonitorDisplayInfo[] { pri150, secRight100 };

            NativeMethods.RECT crossRight = new NativeMethods.RECT { Left = 1950, Top = 100, Right = 2532, Bottom = 154 };
            HudWindow.ClampMovingRectMultiMonitor(ref crossRight, rightDual, true, new NativeMethods.POINT { X = 2150, Y = 120 });
            if (crossRight.Left != 1950 || crossRight.Right != 2532 || crossRight.Top != 100) return false;

            NativeMethods.RECT pastFarRight = new NativeMethods.RECT { Left = 3900, Top = 100, Right = 4288, Bottom = 136 };
            HudWindow.ClampMovingRectMultiMonitor(ref pastFarRight, rightDual, true, new NativeMethods.POINT { X = 4070, Y = 120 });
            if (pastFarRight.Right != 4080 || pastFarRight.Left != (4080 - 388)) return false;

            NativeMethods.RECT crossBackLeft = new NativeMethods.RECT { Left = 1980, Top = 100, Right = 2368, Bottom = 136 };
            HudWindow.ClampMovingRectMultiMonitor(ref crossBackLeft, rightDual, true, new NativeMethods.POINT { X = 2180, Y = 120 });
            if (crossBackLeft.Left != 1980 || crossBackLeft.Right != 2368) return false;

            NativeMethods.RECT overhangDrag = new NativeMethods.RECT { Left = 1900, Top = 1200, Right = 2482, Bottom = 1254 };
            HudWindow.ClampMovingRectMultiMonitor(ref overhangDrag, rightDual, true, new NativeMethods.POINT { X = 2140, Y = 1220 });
            if (overhangDrag.Right != 2160 || overhangDrag.Left != (2160 - 582)) return false;

            NativeMethods.RECT tallStraddle = new NativeMethods.RECT { Left = 2000, Top = 850, Right = 2388, Bottom = 1250 };
            HudWindow.ClampMovingRectMultiMonitor(ref tallStraddle, rightDual, true, new NativeMethods.POINT { X = 2190, Y = 865 });
            if (tallStraddle.Top != 850 || tallStraddle.Bottom != 1250) return false;

            NativeMethods.RECT tallInSec = new NativeMethods.RECT { Left = 2200, Top = 850, Right = 2588, Bottom = 1250 };
            HudWindow.ClampMovingRectMultiMonitor(ref tallInSec, rightDual, true, new NativeMethods.POINT { X = 2300, Y = 865 });
            if (tallInSec.Bottom != (1040 - HudWindow.BottomWorkMarginPhys) || tallInSec.Height != 400) return false;

            NativeMethods.RECT straddleDrop = new NativeMethods.RECT { Left = 1750, Top = 100, Right = 2332, Bottom = 154 };
            if (HudWindow.ResolveDropTargetMonitorIndex(straddleDrop, rightDual, true, new NativeMethods.POINT { X = 2220, Y = 120 }) != 1) return false;
            if (HudWindow.ResolveDropTargetMonitorIndex(straddleDrop, rightDual, true, new NativeMethods.POINT { X = 2120, Y = 120 }) != 0) return false;

            NativeMethods.MonitorDisplayInfo secLeft100 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = -1920, Top = 0, Right = 0, Bottom = 1080 },
                WorkRect = new NativeMethods.RECT { Left = -1920, Top = 0, Right = 0, Bottom = 1040 },
                Dpi = 96,
                IsPrimary = false
            };
            NativeMethods.MonitorDisplayInfo[] leftDual = new NativeMethods.MonitorDisplayInfo[] { pri150, secLeft100 };

            NativeMethods.RECT crossNegX = new NativeMethods.RECT { Left = -240, Top = 80, Right = 342, Bottom = 134 };
            HudWindow.ClampMovingRectMultiMonitor(ref crossNegX, leftDual, true, new NativeMethods.POINT { X = -20, Y = 100 });
            if (crossNegX.Left != -240 || crossNegX.Right != 342) return false;

            NativeMethods.RECT pastNegLeft = new NativeMethods.RECT { Left = -2050, Top = 80, Right = -1662, Bottom = 116 };
            HudWindow.ClampMovingRectMultiMonitor(ref pastNegLeft, leftDual, true, new NativeMethods.POINT { X = -1910, Y = 100 });
            if (pastNegLeft.Left != -1920 || pastNegLeft.Width != 388) return false;

            NativeMethods.MonitorDisplayInfo secTop125 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = 0, Top = -1080, Right = 1920, Bottom = 0 },
                WorkRect = new NativeMethods.RECT { Left = 0, Top = -1080, Right = 1920, Bottom = -40 },
                Dpi = 120,
                IsPrimary = false
            };
            NativeMethods.MonitorDisplayInfo[] topDual = new NativeMethods.MonitorDisplayInfo[] { pri150, secTop125 };

            NativeMethods.RECT crossNegY = new NativeMethods.RECT { Left = 400, Top = -200, Right = 885, Bottom = -155 };
            HudWindow.ClampMovingRectMultiMonitor(ref crossNegY, topDual, true, new NativeMethods.POINT { X = 600, Y = -180 });
            if (crossNegY.Top != -200 || crossNegY.Bottom != -155) return false;

            NativeMethods.RECT crossDownFromTop = new NativeMethods.RECT { Left = 400, Top = -20, Right = 885, Bottom = 25 };
            HudWindow.ClampMovingRectMultiMonitor(ref crossDownFromTop, topDual, true, new NativeMethods.POINT { X = 600, Y = -5 });
            if (crossDownFromTop.Top != -20 || crossDownFromTop.Bottom != 25) return false;

            NativeMethods.MonitorDisplayInfo pri100 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 1920, Bottom = 1080 },
                WorkRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 1920, Bottom = 1040 },
                Dpi = 96,
                IsPrimary = true
            };
            NativeMethods.MonitorDisplayInfo secBottom100 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = 0, Top = 1080, Right = 1920, Bottom = 2160 },
                WorkRect = new NativeMethods.RECT { Left = 0, Top = 1080, Right = 1920, Bottom = 2120 },
                Dpi = 96,
                IsPrimary = false
            };
            NativeMethods.MonitorDisplayInfo[] bottomDual = new NativeMethods.MonitorDisplayInfo[] { pri100, secBottom100 };

            NativeMethods.RECT crossBottom = new NativeMethods.RECT { Left = 500, Top = 1060, Right = 888, Bottom = 1096 };
            HudWindow.ClampMovingRectMultiMonitor(ref crossBottom, bottomDual, true, new NativeMethods.POINT { X = 650, Y = 1070 });
            if (crossBottom.Top != 1060 || crossBottom.Bottom != 1096) return false;

            NativeMethods.MonitorDisplayInfo secRight150 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = 1920, Top = 0, Right = 4080, Bottom = 1440 },
                WorkRect = new NativeMethods.RECT { Left = 1920, Top = 0, Right = 4080, Bottom = 1380 },
                Dpi = 144,
                IsPrimary = false
            };
            NativeMethods.MonitorDisplayInfo[] revMixed = new NativeMethods.MonitorDisplayInfo[] { pri100, secRight150 };
            int ix, iy, iw, ih;
            uint idpi;
            NativeMethods.RECT iwork;
            string ianchor;
            bool usedSaved;
            HudWindow.ResolveInitialPhysicalBounds(
                2100, 100, 1400, 67, 388, 36, revMixed, pri100,
                out ix, out iy, out iw, out ih, out idpi, out iwork, out ianchor, out usedSaved);
            if (!usedSaved || ix != 2100 || iy != 100 || iw != 582 || ih != 54 || idpi != 144 || iwork.Left != 1920) return false;

            HudWindow.ResolveInitialPhysicalBounds(
                -1200, 80, -1200, 80, 388, 36, leftDual, pri150,
                out ix, out iy, out iw, out ih, out idpi, out iwork, out ianchor, out usedSaved);
            if (!usedSaved || ix != -1200 || iy != 80 || iw != 388 || ih != 36 || idpi != 96 || iwork.Left != -1920) return false;

            HudWindow.ResolveInitialPhysicalBounds(
                400, -800, 320, -640, 388, 36, topDual, pri150,
                out ix, out iy, out iw, out ih, out idpi, out iwork, out ianchor, out usedSaved);
            if (!usedSaved || ix != 400 || iy != -800 || iw != 485 || ih != 45 || idpi != 120 || iwork.Top != -1080) return false;

            HudWindow.ResolveInitialPhysicalBounds(
                null, null, 3600, 20, 388, 36, rightDual, pri150,
                out ix, out iy, out iw, out ih, out idpi, out iwork, out ianchor, out usedSaved);
            if (!usedSaved || ix != 3600 || iy != 20 || iw != 388 || ih != 36 || idpi != 96 || iwork.Left != 2160) return false;

            NativeMethods.MonitorDisplayInfo[] singleOnly = new NativeMethods.MonitorDisplayInfo[] { pri150 };
            HudWindow.ResolveInitialPhysicalBounds(
                3600, 20, 3600, 20, 388, 36, singleOnly, pri150,
                out ix, out iy, out iw, out ih, out idpi, out iwork, out ianchor, out usedSaved);
            if (usedSaved || idpi != 144 || iw != 582 || ih != 54 || ix != (2160 - 582 - 24) || iy != 24 || ianchor != "top-right") return false;

            HostOptions physOpts = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(physOpts, "{\"hud\":{\"x\":-1200,\"y\":80,\"physX\":-12000,\"physY\":-800}}");
            if (physOpts.InitialPhysicalX != -12000 || physOpts.InitialPhysicalY != -800) return false;

            HostOptions sentinelPhys = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(sentinelPhys, "{\"hud\":{\"physX\":-32000,\"physY\":-32000}}");
            if (sentinelPhys.InitialPhysicalX.HasValue || sentinelPhys.InitialPhysicalY.HasValue) return false;

            NativeMethods.RECT negOld = new NativeMethods.RECT { Left = 400, Top = -900, Right = 885, Bottom = -855 };
            int? negNudge = null;
            int negOutY, negReqH = 300;
            HudWindow.ComputeLockedTopVerticalBounds(negOld, secTop125.WorkRect, 1.25, true, false, 85, ref negNudge, out negOutY, ref negReqH);
            if (negOutY != -900 || negReqH != 300 || (negOutY + negReqH) > HudWindow.GetSafeWorkBottom(secTop125.WorkRect)) return false;

            HudWindow.ResolveInitialPhysicalBounds(
                null, null, 1800, 100, 388, 36, revMixed, pri100,
                out ix, out iy, out iw, out ih, out idpi, out iwork, out ianchor, out usedSaved);
            if (!usedSaved || idpi != 144 || iw != 582 || ih != 54 || ix != 1920 || iy != 100 || iwork.Left != 1920) return false;

            NativeMethods.RECT rtBefore = new NativeMethods.RECT { Left = 400, Top = -900, Right = 885, Bottom = -855 };
            NativeMethods.RECT rtAfterDrifted = new NativeMethods.RECT { Left = 420, Top = -880, Right = 903, Bottom = -836 };
            int sxOut, syOut, swOut, shOut;
            bool didReconcile;
            HudWindow.ComputeSettledDragRect(
                rtBefore, rtAfterDrifted, 120, 120, 120, 120, true, 388, 36, secTop125.WorkRect,
                true, new NativeMethods.POINT { X = 660, Y = -860 },
                out sxOut, out syOut, out swOut, out shOut, out didReconcile);
            if (!didReconcile || swOut != 485 || shOut != 45 || sxOut < secTop125.WorkRect.Left || (sxOut + swOut) > secTop125.WorkRect.Right) return false;

            HudWindow.ComputeSettledDragRect(
                rtBefore, rtAfterDrifted, 120, 120, 120, 120, false, 388, 36, secTop125.WorkRect,
                false, new NativeMethods.POINT(),
                out sxOut, out syOut, out swOut, out shOut, out didReconcile);
            if (!didReconcile || swOut != 485 || shOut != 45) return false;

            return true;
        }

        private static bool VerifyIconModeAndEdgeDockLogic()
        {
            if (HudWindow.NormalizeViewMode("icon") != "icon") return false;
            if (HudWindow.NormalizeViewMode("pill") != "pill") return false;
            if (HudWindow.NormalizeViewMode("stack") != "stack") return false;
            if (HudWindow.NormalizeEdgeDock("left") != "left") return false;
            if (HudWindow.NormalizeEdgeDock("right") != "right") return false;
            if (HudWindow.NormalizeEdgeDock("top") != "none") return false;

            if (HudWindow.IsRectInvalidOrMinimized(1868, 16, 36, 36, "icon", false)) return false;
            if (HudWindow.IsRectInvalidOrMinimized(1914, 16, 6, 36, "icon", true)) return false;
            if (!HudWindow.IsRectInvalidOrMinimized(-32000, -32000, 36, 36, "icon", false)) return false;
            if (!HudWindow.IsRectInvalidOrMinimized(100, 100, 0, 36, "icon", true)) return false;

            NativeMethods.MonitorDisplayInfo monLeft = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = -1920, Top = 0, Right = 0, Bottom = 1080 },
                WorkRect = new NativeMethods.RECT { Left = -1920, Top = 0, Right = 0, Bottom = 1040 },
                Dpi = 96,
                IsPrimary = false,
            };
            NativeMethods.MonitorDisplayInfo monRight = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 1920, Bottom = 1080 },
                WorkRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 1920, Bottom = 1040 },
                Dpi = 96,
                IsPrimary = true,
            };
            NativeMethods.MonitorDisplayInfo[] dual = new NativeMethods.MonitorDisplayInfo[] { monLeft, monRight };

            NativeMethods.RECT nearInnerSeam = new NativeMethods.RECT { Left = 4, Top = 100, Right = 40, Bottom = 136 };
            if (HudWindow.DetectOuterEdgeDock(nearInnerSeam, monRight, dual, 96, true) != "none") return false;

            NativeMethods.RECT nearOuterRight = new NativeMethods.RECT { Left = 1880, Top = 100, Right = 1916, Bottom = 136 };
            if (HudWindow.DetectOuterEdgeDock(nearOuterRight, monRight, dual, 96, true) != "right") return false;

            NativeMethods.RECT nearOuterLeft = new NativeMethods.RECT { Left = -1915, Top = 100, Right = -1879, Bottom = 136 };
            if (HudWindow.DetectOuterEdgeDock(nearOuterLeft, monLeft, dual, 96, true) != "left") return false;

            NativeMethods.RECT nearTopCenter = new NativeMethods.RECT { Left = 800, Top = 0, Right = 836, Bottom = 36 };
            if (HudWindow.DetectOuterEdgeDock(nearTopCenter, monRight, dual, 96, true) != "none") return false;

            if (HudWindow.DetectOuterEdgeDock(nearOuterRight, monRight, dual, 96, false) != "none") return false;

            NativeMethods.RECT stripR = HudWindow.ComputeEdgeStripRect("right", 120, monRight.WorkRect, 144);
            if (stripR.Right != 1920 || stripR.Width != 9 || stripR.Height != 54 || stripR.Top != 120) return false;
            NativeMethods.RECT stripL = HudWindow.ComputeEdgeStripRect("left", 120, monLeft.WorkRect, 96);
            if (stripL.Left != -1920 || stripL.Width != 6 || stripL.Height != 36 || stripL.Top != 120) return false;
            if (HudWindow.ComputeEdgeTuckedX("right", 388, monRight.WorkRect, 96) != 1914) return false;
            if (HudWindow.ComputeEdgeTuckedX("left", 388, monLeft.WorkRect, 96) != -2302) return false;
            if (HudWindow.ComputeEdgeTuckedX("right", 582, monRight.WorkRect, 144) != 1911) return false;
            if (HudWindow.ComputeEdgeTuckedX("left", 582, monRight.WorkRect, 144) != -573) return false;

            int ix, iy, iw, ih;
            uint idpi;
            NativeMethods.RECT iwork;
            string ianchor;
            bool iused;
            HudWindow.ResolveInitialPhysicalBounds(null, null, null, null, 36, 36, dual, monRight,
                out ix, out iy, out iw, out ih, out idpi, out iwork, out ianchor, out iused);
            if (iw != 36 || ih != 36 || ianchor != "top-right") return false;

            NativeMethods.RECT rightHalfExpanded = new NativeMethods.RECT { Left = 1400, Top = 40, Right = 1788, Bottom = 260 };
            if (HudWindow.ComputeHorizontalResizeLeft(rightHalfExpanded, 36, "none", monRight.WorkRect) != 1400) return false;
            NativeMethods.RECT rightHalfIcon = new NativeMethods.RECT { Left = 1400, Top = 40, Right = 1436, Bottom = 76 };
            if (HudWindow.ComputeHorizontalResizeLeft(rightHalfIcon, 388, "none", monRight.WorkRect) != 1400) return false;
            NativeMethods.RECT nearRightIcon = new NativeMethods.RECT { Left = 1860, Top = 40, Right = 1896, Bottom = 76 };
            if (HudWindow.ComputeHorizontalResizeLeft(nearRightIcon, 388, "none", monRight.WorkRect) != 1532) return false;
            if (HudWindow.ComputeHorizontalResizeLeft(rightHalfExpanded, 36, "right", monRight.WorkRect) != 1884) return false;
            if (HudWindow.ComputeHorizontalResizeLeft(rightHalfExpanded, 36, "left", monRight.WorkRect) != 0) return false;

            HostOptions cfgOpts = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(cfgOpts, "{\"hud\":{\"viewMode\":\"icon\",\"edgeAutoHide\":true,\"edgeDock\":\"right\"}}");
            if (cfgOpts.ViewMode != "icon" || !cfgOpts.EdgeAutoHide || cfgOpts.EdgeDock != "right") return false;
            HostOptions cfgOff = new HostOptions();
            HostOptions.ApplyHudConfigFromJson(cfgOff, "{\"hud\":{\"edgeAutoHide\":false,\"edgeDock\":\"left\"}}");
            if (cfgOff.EdgeAutoHide || cfgOff.EdgeDock != "none") return false;

            if (HudWindow.ComputeEdgeSlideDurationMs(36, 96, true) != 165) return false;
            if (HudWindow.ComputeEdgeSlideDurationMs(54, 144, false) != 175) return false;
            if (HudWindow.ComputeEdgeSlideDurationMs(320, 96, true) != 240) return false;
            if (HudWindow.ComputeEdgeSlideDurationMs(480, 144, false) != 260) return false;
            if (HudWindow.NormalizeEdgeVisualState("running") != "running") return false;
            if (HudWindow.NormalizeEdgeVisualState("ALERT") != "alert") return false;
            if (HudWindow.NormalizeEdgeVisualState("approval") != "approval") return false;
            if (HudWindow.NormalizeEdgeVisualState("APPROVAL") != "approval") return false;
            if (HudWindow.NormalizeEdgeVisualState("offline") != "offline") return false;
            if (HudWindow.NormalizeEdgeVisualState("bogus") != "idle") return false;

            using (Bitmap bmpR = EdgeStripForm.CreateStripBitmap(6, 36, "right", "running", 96))
            {
                if (bmpR.Width != 6 || bmpR.Height != 36) return false;
                if (bmpR.GetPixel(0, 0).A >= 80) return false;
                Color mid = bmpR.GetPixel(4, 18);
                if (mid.A != 255 || mid.B < 240 || mid.R > 60) return false;
            }
            using (Bitmap bmpL = EdgeStripForm.CreateStripBitmap(9, 54, "left", "alert", 144))
            {
                if (bmpL.Width != 9 || bmpL.Height != 54) return false;
                if (bmpL.GetPixel(8, 0).A >= 80) return false;
                Color mid = bmpL.GetPixel(2, 27);
                if (mid.A != 255 || mid.R < 210 || mid.G > 40) return false;
            }
            using (Bitmap bmpIdle = EdgeStripForm.CreateStripBitmap(6, 36, "right", "idle", 96))
            {
                Color mid = bmpIdle.GetPixel(4, 18);
                if (mid.A < 130 || mid.A > 165) return false;
            }

            return true;
        }

        private static bool VerifyApprovalEdgeStripLogic()
        {
            if (HudWindow.NormalizeEdgeVisualState("approval") != "approval") return false;
            if (EdgeStripForm.NormalizeVisualState("APPROVAL") != "approval") return false;
            Color expectedAmber = EdgeStripForm.ResolveStripFillColor("approval");
            if (expectedAmber.A != 255 || expectedAmber.R != 245 || expectedAmber.G != 158 || expectedAmber.B != 11)
                return false;

            using (Bitmap bmpApproval = EdgeStripForm.CreateStripBitmap(6, 36, "right", "approval", 96))
            {
                if (bmpApproval.Width != 6 || bmpApproval.Height != 36) return false;
                if (bmpApproval.GetPixel(0, 0).A >= 80) return false;
                Color mid = bmpApproval.GetPixel(4, 18);
                if (mid.A != 255 || mid.R < 235 || mid.G < 145 || mid.G > 170 || mid.B > 25)
                    return false;
            }
            using (Bitmap bmpApprovalLeft = EdgeStripForm.CreateStripBitmap(9, 54, "left", "approval", 144))
            {
                if (bmpApprovalLeft.Width != 9 || bmpApprovalLeft.Height != 54) return false;
                if (bmpApprovalLeft.GetPixel(8, 0).A >= 80) return false;
                Color mid = bmpApprovalLeft.GetPixel(2, 27);
                if (mid.A != 255 || mid.R < 235 || mid.G < 145 || mid.G > 170 || mid.B > 25)
                    return false;
            }
            return true;
        }

        private static bool VerifyDisplayTopologyLogic()
        {
            int debounceMs = DisplayTopology.DisplayChangeDebounceMs;
            int maxTopologies = DisplayTopology.MaxSavedTopologies;
            if (debounceMs != 1500) return false;
            if (maxTopologies != 16) return false;

            NativeMethods.MonitorDisplayInfo pri150 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 2160, Bottom = 1440 },
                WorkRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 2160, Bottom = 1380 },
                Dpi = 144,
                IsPrimary = true
            };
            NativeMethods.MonitorDisplayInfo pri100 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 2160, Bottom = 1440 },
                WorkRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 2160, Bottom = 1400 },
                Dpi = 96,
                IsPrimary = true
            };
            NativeMethods.MonitorDisplayInfo secRight100 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = 2160, Top = 0, Right = 4080, Bottom = 1080 },
                WorkRect = new NativeMethods.RECT { Left = 2160, Top = 0, Right = 4080, Bottom = 1040 },
                Dpi = 96,
                IsPrimary = false
            };
            NativeMethods.MonitorDisplayInfo secLeft100 = new NativeMethods.MonitorDisplayInfo
            {
                MonitorRect = new NativeMethods.RECT { Left = -1920, Top = 0, Right = 0, Bottom = 1080 },
                WorkRect = new NativeMethods.RECT { Left = -1920, Top = 0, Right = 0, Bottom = 1040 },
                Dpi = 96,
                IsPrimary = false
            };

            string singleFp = DisplayTopology.ComputeFingerprint(new NativeMethods.MonitorDisplayInfo[] { pri150 });
            string singleDpi100Fp = DisplayTopology.ComputeFingerprint(new NativeMethods.MonitorDisplayInfo[] { pri100 });
            string dualOrderA = DisplayTopology.ComputeFingerprint(new NativeMethods.MonitorDisplayInfo[] { pri150, secRight100 });
            string dualOrderB = DisplayTopology.ComputeFingerprint(new NativeMethods.MonitorDisplayInfo[] { secRight100, pri150 });
            string leftDualFp = DisplayTopology.ComputeFingerprint(new NativeMethods.MonitorDisplayInfo[] { pri150, secLeft100 });

            if (singleFp != "1|0,0,2160,1440@144") return false;
            if (singleDpi100Fp != "1|0,0,2160,1440@96") return false;
            if (dualOrderA != "2|0,0,2160,1440@144;2160,0,1920,1080@96") return false;
            if (dualOrderA != dualOrderB) return false;
            if (singleFp == dualOrderA || singleFp == singleDpi100Fp) return false;
            if (leftDualFp != "2|-1920,0,1920,1080@96;0,0,2160,1440@144") return false;

            Dictionary<string, TopologyPosition> store = new Dictionary<string, TopologyPosition>(StringComparer.Ordinal);
            for (int i = 1; i <= 20; i++)
            {
                string key = string.Format(CultureInfo.InvariantCulture, "1|0,0,{0},1080@96", 1000 + i);
                DisplayTopology.UpsertPosition(store, key, new TopologyPosition
                {
                    Left = 100 + i,
                    Top = 50 + i,
                    Dock = (i % 2 == 0) ? "right" : "none",
                    Width = 388,
                    Height = 240,
                    AnchorCorner = "top-right",
                    UpdatedAtMs = 1000L + i
                });
            }
            if (store.Count != DisplayTopology.MaxSavedTopologies) return false;
            if (store.ContainsKey("1|0,0,1001,1080@96") || store.ContainsKey("1|0,0,1004,1080@96")) return false;
            if (!store.ContainsKey("1|0,0,1005,1080@96") || !store.ContainsKey("1|0,0,1020,1080@96")) return false;

            Dictionary<string, object> serialized = DisplayTopology.SerializePositionsByTopology(store);
            Dictionary<string, TopologyPosition> reparsed = DisplayTopology.ParsePositionsByTopology(serialized);
            TopologyPosition checkPos;
            if (reparsed.Count != 16 || !reparsed.TryGetValue("1|0,0,1020,1080@96", out checkPos)
                || checkPos == null || checkPos.Left != 120 || checkPos.Top != 70 || checkPos.Dock != "right")
                return false;

            DisplayChangeDebouncer debouncer = new DisplayChangeDebouncer();
            DateTime t0 = new DateTime(2026, 1, 1, 0, 0, 0, DateTimeKind.Utc);
            if (debouncer.Pending || debouncer.IsReady(t0)) return false;
            debouncer.RecordEvent("display_change", t0);
            if (!debouncer.Pending || debouncer.IsReady(t0.AddMilliseconds(1499))) return false;
            if (!debouncer.IsReady(t0.AddMilliseconds(1500))) return false;
            debouncer.RecordEvent("display_change", t0.AddMilliseconds(1000));
            if (debouncer.IsReady(t0.AddMilliseconds(2499)) || !debouncer.IsReady(t0.AddMilliseconds(2500))) return false;
            debouncer.Consume();
            if (debouncer.Pending || debouncer.IsReady(t0.AddMilliseconds(5000))) return false;

            return true;
        }

        private static bool VerifyHostActivatorFilterLogic()
        {
            if (!HostActivator.IsAntigravityProcessName("Antigravity.exe")) return false;
            if (!HostActivator.IsAntigravityProcessName("antigravity")) return false;
            if (HostActivator.IsAntigravityProcessName("FlowPilotHost.exe")) return false;
            if (!HostActivator.IsFlowPilotProcessName("FlowPilotHost.exe")) return false;

            NativeMethods.RECT normalRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 1440, Bottom = 900 };
            NativeMethods.RECT tinyRect = new NativeMethods.RECT { Left = 0, Top = 0, Right = 64, Bottom = 32 };
            NativeMethods.RECT iconicRect = new NativeMethods.RECT { Left = -32000, Top = -32000, Right = -31840, Bottom = -31972 };

            int prio;
            if (!HostActivator.IsCandidateHostWindow(true, false, false, 4000u, 5000u, "Antigravity.exe", true, "Chrome_WidgetWin_1", 0L, false, "Antigravity", normalRect, out prio) || prio != 3)
                return false;
            if (!HostActivator.IsCandidateHostWindow(true, false, false, 4001u, 5000u, "Antigravity.exe", false, "Chrome_WidgetWin_1", 0L, false, "Antigravity", normalRect, out prio) || prio != 2)
                return false;
            if (!HostActivator.IsCandidateHostWindow(true, false, true, 4000u, 5000u, "Antigravity.exe", true, "Chrome_WidgetWin_1", 0L, false, "Antigravity", iconicRect, out prio) || prio != 3)
                return false;
            if (HostActivator.IsCandidateHostWindow(true, false, false, 5000u, 5000u, "FlowPilotHost.exe", false, "WindowsForms10.Window", 0L, false, "Flow Pilot HUD", normalRect, out prio))
                return false;
            if (HostActivator.IsCandidateHostWindow(true, false, false, 4000u, 5000u, "Antigravity.exe", true, "Chrome_WidgetWin_1", NativeMethods.WS_EX_TOOLWINDOW, false, "Antigravity", normalRect, out prio))
                return false;
            if (HostActivator.IsCandidateHostWindow(true, false, false, 4000u, 5000u, "Antigravity.exe", true, "Chrome_WidgetWin_1", 0L, false, "Antigravity", tinyRect, out prio))
                return false;
            if (HostActivator.IsCandidateHostWindow(true, false, false, 4000u, 5000u, "Antigravity.exe", true, "Chrome_WidgetWin_1", 0L, true, "Antigravity", normalRect, out prio))
                return false;
            if (HostActivator.IsCandidateHostWindow(true, false, false, 4000u, 5000u, "Antigravity.exe", true, "Chrome_WidgetWin_1", 0L, false, "", normalRect, out prio))
                return false;

            return true;
        }

        private static int RunSelfTest(HostOptions opts)
        {
            try
            {
                string wvVer = CoreWebView2Environment.GetAvailableBrowserVersionString();
                uint primaryDpi;
                NativeMethods.RECT work = NativeMethods.GetPrimaryWorkArea(out primaryDpi);
                uint cursorDpi;
                NativeMethods.RECT cursorWork = NativeMethods.GetCursorOrPrimaryWorkArea(out cursorDpi);
                bool cursorWorkAreaOk = cursorWork.Width > 0 && cursorWork.Height > 0 && cursorDpi >= 72 && cursorDpi <= 576;
                NativeMethods.MonitorDisplayInfo[] liveMonitors = NativeMethods.GetAllMonitors();
                bool liveMonitorsOk = liveMonitors != null && liveMonitors.Length >= 1;
                string liveTopologyKey = DisplayTopology.ComputeFingerprint(liveMonitors);
                bool dwm = NativeMethods.IsDwmActive();

                Dictionary<string, int> edgeMap;
                bool edgeOk = VerifyEdgeHitTestMappings(out edgeMap);
                bool lockTopOk = VerifyLockTopAndAnchorLogic();
                bool configPreloadOk = VerifyConfigPreloadLogic();
                bool workAreaDpiOk = VerifyWorkAreaAndDpiCeilingLogic();
                bool closeGuardOk = VerifyCloseGuardLogic();
                bool workAreaRecoveryOk = VerifyWorkAreaRecoveryLogic();
                bool loopbackUrlGuardOk = VerifyLoopbackUrlGuardLogic();
                bool multiMonitorDragOk = VerifyMultiMonitorDragAndDpiLogic()
                    && HudWindow.ShouldIgnoreDpiSuggestedRect(false, false, 144u, 96u, false)
                    && HudWindow.ShouldIgnoreDpiSuggestedRect(false, true, 144u, 96u, false)
                    && !HudWindow.ShouldIgnoreDpiSuggestedRect(false, true, 96u, 96u, false)
                    && !HudWindow.ShouldIgnoreDpiSuggestedRect(false, true, 144u, 96u, true);
                bool iconAndEdgeDockOk = VerifyIconModeAndEdgeDockLogic();
                bool approvalEdgeStripOk = VerifyApprovalEdgeStripLogic();
                bool displayTopologyOk = VerifyDisplayTopologyLogic();
                bool hostActivatorFilterOk = VerifyHostActivatorFilterLogic();
                bool topMostOcclusionGuardOk = VerifyTopMostOcclusionGuardLogic();
                int mmiSize = Marshal.SizeOf(typeof(NativeMethods.MINMAXINFO));
                bool mmiOk = (mmiSize == 40);

                bool lowMemEnumOk = ((int)CoreWebView2MemoryUsageTargetLevel.Low == 1);
                bool equalWidthOk = string.Equals(HudWindow.HostVersion, "4.0.0", StringComparison.Ordinal)
                    && (HudWindow.DefaultPillLogicalWidth == HudWindow.DefaultStackLogicalWidth)
                    && (HudWindow.DefaultPillLogicalWidth == 388)
                    && (HudWindow.MinPillLogicalWidth == HudWindow.MinStackLogicalWidth)
                    && (HudWindow.MinPillLogicalWidth == 320)
                    && (HudWindow.DefaultPillLogicalHeight == 36)
                    && (HudWindow.MinPillLogicalHeight == 34)
                    && (HudWindow.MinStackLogicalHeight == 68);
                bool argsOk = HudWindow.LightweightBrowserArgs.IndexOf("SpareRendererForSitePerProcess", StringComparison.Ordinal) >= 0
                    && HudWindow.LightweightBrowserArgs.IndexOf("--renderer-process-limit=1", StringComparison.Ordinal) >= 0
                    && HudWindow.LightweightBrowserArgs.IndexOf("disable-" + "gpu", StringComparison.OrdinalIgnoreCase) < 0;

                string testMutexName = MutexName + "_SelfTest_" + System.Diagnostics.Process.GetCurrentProcess().Id.ToString(CultureInfo.InvariantCulture);
                bool mutexOk = false, secondBlocked = false;
                IntPtr h1 = NativeMethods.CreateMutexW(IntPtr.Zero, false, testMutexName);
                if (h1 != IntPtr.Zero)
                {
                    try
                    {
                        uint waitRc = NativeMethods.WaitForSingleObject(h1, 0);
                        mutexOk = (waitRc == NativeMethods.WAIT_OBJECT_0 || waitRc == NativeMethods.WAIT_ABANDONED);
                        if (mutexOk)
                        {
                            try
                            {
                                IntPtr h2 = NativeMethods.CreateMutexW(IntPtr.Zero, false, testMutexName);
                                if (h2 != IntPtr.Zero)
                                {
                                    try
                                    {
                                        bool existsFlag = (Marshal.GetLastWin32Error() == 183);
                                        uint crossThreadWait = 0;
                                        Thread contender = new Thread(delegate() { crossThreadWait = NativeMethods.WaitForSingleObject(h2, 0); });
                                        contender.IsBackground = true;
                                        contender.Start();
                                        contender.Join(1000);
                                        secondBlocked = existsFlag && (crossThreadWait == NativeMethods.WAIT_TIMEOUT);
                                    }
                                    finally { NativeMethods.CloseHandle(h2); }
                                }
                            }
                            finally { NativeMethods.ReleaseMutex(h1); }
                        }
                    }
                    finally { NativeMethods.CloseHandle(h1); }
                }

                bool prodMutexAlreadyHeld = false;
                IntPtr hProd = NativeMethods.CreateMutexW(IntPtr.Zero, false, MutexName);
                if (hProd != IntPtr.Zero)
                {
                    prodMutexAlreadyHeld = (Marshal.GetLastWin32Error() == 183);
                    NativeMethods.CloseHandle(hProd);
                }

                bool allOk = !string.IsNullOrEmpty(wvVer)
                    && mutexOk && secondBlocked && edgeOk && lockTopOk
                    && configPreloadOk && workAreaDpiOk && mmiOk && lowMemEnumOk && equalWidthOk && argsOk
                    && closeGuardOk && workAreaRecoveryOk && cursorWorkAreaOk && loopbackUrlGuardOk
                    && liveMonitorsOk && multiMonitorDragOk && iconAndEdgeDockOk
                    && approvalEdgeStripOk && displayTopologyOk && hostActivatorFilterOk
                    && topMostOcclusionGuardOk;

                int resolvedStackWidth = (opts.SavedStackWidth.HasValue && opts.SavedStackWidth.Value >= HudWindow.MinStackLogicalWidth && opts.SavedStackWidth.Value <= 960)
                    ? opts.SavedStackWidth.Value
                    : HudWindow.DefaultStackLogicalWidth;
                double curScale = (primaryDpi >= 72 ? primaryDpi : 96u) / 96.0;
                int curTopPhys = opts.InitialLogicalY.HasValue
                    ? (int)Math.Round(opts.InitialLogicalY.Value * curScale)
                    : (work.Top + (int)Math.Round(16 * curScale));

                Dictionary<string, object> info = new Dictionary<string, object>();
                info["ok"] = allOk;
                info["version"] = HudWindow.HostVersion;
                info["webview2Version"] = wvVer;
                info["memoryUsageTargetLevel"] = lowMemEnumOk ? "Low" : "Unknown";
                info["lightweightBrowserArgsOk"] = argsOk;
                info["mutexName"] = MutexName;
                info["mutexAcquired"] = mutexOk;
                info["duplicateDetected"] = secondBlocked;
                info["productionHudCurrentlyActive"] = prodMutexAlreadyHeld;
                info["edgeHitTestOk"] = edgeOk;
                info["edgeHitTestMap"] = edgeMap;
                info["lockTopAnchorOk"] = lockTopOk;
                info["configPreloadOk"] = configPreloadOk;
                info["workAreaDpiOk"] = workAreaDpiOk;
                info["closeGuardOk"] = closeGuardOk;
                info["workAreaRecoveryOk"] = workAreaRecoveryOk;
                info["loopbackUrlGuardOk"] = loopbackUrlGuardOk;
                info["cursorWorkAreaOk"] = cursorWorkAreaOk;
                info["liveMonitorCount"] = liveMonitors != null ? liveMonitors.Length : 0;
                info["currentTopologyKey"] = liveTopologyKey;
                info["displayChangeDebounceMs"] = DisplayTopology.DisplayChangeDebounceMs;
                info["multiMonitorDragOk"] = multiMonitorDragOk;
                info["iconAndEdgeDockOk"] = iconAndEdgeDockOk;
                info["approvalEdgeStripOk"] = approvalEdgeStripOk;
                info["displayTopologyOk"] = displayTopologyOk;
                info["hostActivatorFilterOk"] = hostActivatorFilterOk;
                info["topMostOcclusionGuardOk"] = topMostOcclusionGuardOk;
                info["equalWidthOk"] = equalWidthOk;
                info["minMaxInfoSize"] = mmiSize;
                info["defaultStackWidth"] = HudWindow.DefaultStackLogicalWidth;
                info["defaultPillWidth"] = HudWindow.DefaultPillLogicalWidth;
                info["defaultPillHeight"] = HudWindow.DefaultPillLogicalHeight;
                info["resolvedStackWidth"] = resolvedStackWidth;
                info["resolvedCustomHeight"] = opts.SavedCustomHeight;
                info["resolvedAnchor"] = opts.AnchorCorner;
                info["minStackSize"] = new int[] { HudWindow.MinStackLogicalWidth, HudWindow.MinStackLogicalHeight };
                info["minPillSize"] = new int[] { HudWindow.MinPillLogicalWidth, HudWindow.MinPillLogicalHeight };
                info["dwmEnabled"] = dwm;
                info["primaryDpi"] = primaryDpi;
                info["workArea"] = new int[] { work.Left, work.Top, work.Right, work.Bottom };
                info["bottomWorkMarginPhys"] = HudWindow.BottomWorkMarginPhys;
                info["availBelowCssPxAtSavedY"] = HudWindow.ComputeAvailBelowCssPx(curTopPhys, work, curScale);
                info["is64BitProcess"] = Environment.Is64BitProcess;
                info["tokenPresent"] = !string.IsNullOrEmpty(opts.HudToken);
                Console.WriteLine(new JavaScriptSerializer().Serialize(info));
                return allOk ? 0 : 1;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("SELF_TEST_ERROR: " + ex.Message);
                return 1;
            }
        }
#endif
    }
}
