using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;

namespace AgyFlowPilot
{
    internal sealed class HostOptions
    {
#if SELF_TEST
        public bool SelfTest;
#endif
        public int ParentPid;
        public int Port;
        public string TargetUrl;
        public string HudToken;
        public string PluginDataDir;
        public string ViewMode = "pill";
        public bool AlwaysOnTop = true;
        public bool EdgeAutoHide = true;
        public string EdgeDock = "none";
        public string AnchorCorner = "top-right";
        public int? SavedStackWidth;
        public int? SavedCustomHeight;
        public int? InitialPhysicalX;
        public int? InitialPhysicalY;
        public int? InitialLogicalX;
        public int? InitialLogicalY;
        public int? InitialLogicalW;
        public int? InitialLogicalH;
        public bool ForceRegionClip;
        public bool HasExplicitPositionArg;
        public Dictionary<string, TopologyPosition> PositionsByTopology =
            new Dictionary<string, TopologyPosition>(StringComparer.Ordinal);

        public static HostOptions Parse(string[] args)
        {
            HostOptions opts = new HostOptions();
            opts.HudToken = (Environment.GetEnvironmentVariable("FLOW_PILOT_HUD_TOKEN") ?? string.Empty).Trim();

            string pluginData = (Environment.GetEnvironmentVariable("PLUGIN_DATA") ?? string.Empty).Trim();
            if (string.IsNullOrEmpty(pluginData))
            {
                string home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
                pluginData = Path.Combine(home, ".gemini", "antigravity", "plugin_data", "agy-flow-pilot");
            }
            opts.PluginDataDir = pluginData;
            LoadSavedHudConfig(opts);

            if (args == null) return opts;
            for (int i = 0; i < args.Length; i++)
            {
                string raw = args[i] ?? string.Empty;
                string key = raw, inlineVal = null;
                int eq = raw.IndexOf('=');
                if (eq > 0) { key = raw.Substring(0, eq); inlineVal = raw.Substring(eq + 1); }

                switch (key.Trim().ToLowerInvariant())
                {
#if SELF_TEST
                    case "--self-test": opts.SelfTest = true; break;
#endif
                    case "--force-region-clip": opts.ForceRegionClip = true; break;
                    case "--parent-pid": case "--ppid": opts.ParentPid = ParseIntArg(args, ref i, inlineVal, opts.ParentPid); break;
                    case "--port": opts.Port = ParseIntArg(args, ref i, inlineVal, opts.Port); break;
                    case "--url": opts.TargetUrl = NextStringArg(args, ref i, inlineVal); break;
                    case "--x":
                        opts.InitialLogicalX = ParseNullableIntArg(args, ref i, inlineVal, opts.InitialLogicalX);
                        opts.InitialPhysicalX = null;
                        opts.InitialPhysicalY = null;
                        opts.HasExplicitPositionArg = true;
                        break;
                    case "--y":
                        opts.InitialLogicalY = ParseNullableIntArg(args, ref i, inlineVal, opts.InitialLogicalY);
                        opts.InitialPhysicalX = null;
                        opts.InitialPhysicalY = null;
                        opts.HasExplicitPositionArg = true;
                        break;
                    case "--phys-x":
                        opts.InitialPhysicalX = ParseNullableIntArg(args, ref i, inlineVal, opts.InitialPhysicalX);
                        opts.HasExplicitPositionArg = true;
                        break;
                    case "--phys-y":
                        opts.InitialPhysicalY = ParseNullableIntArg(args, ref i, inlineVal, opts.InitialPhysicalY);
                        opts.HasExplicitPositionArg = true;
                        break;
                    case "--width": case "--w": opts.InitialLogicalW = ParseNullableIntArg(args, ref i, inlineVal, opts.InitialLogicalW); break;
                    case "--height": case "--h": opts.InitialLogicalH = ParseNullableIntArg(args, ref i, inlineVal, opts.InitialLogicalH); break;
                    case "--view-mode": case "--mode":
                        string vm = NextStringArg(args, ref i, inlineVal);
                        if (!string.IsNullOrEmpty(vm)) opts.ViewMode = HudWindow.NormalizeViewMode(vm);
                        break;
                    case "--anchor": case "--anchor-corner":
                        string ac = NextStringArg(args, ref i, inlineVal);
                        if (!string.IsNullOrEmpty(ac)) opts.AnchorCorner = HudWindow.NormalizeAnchor(ac);
                        break;
                    case "--topmost": case "--always-on-top":
                        string tm = NextStringArg(args, ref i, inlineVal);
                        if (!string.IsNullOrEmpty(tm))
                        {
                            string tml = tm.Trim().ToLowerInvariant();
                            opts.AlwaysOnTop = !(tml == "false" || tml == "0" || tml == "no" || tml == "off");
                        }
                        break;
                }
            }
            return opts;
        }

        private static void LoadSavedHudConfig(HostOptions opts)
        {
            try
            {
                string cfgPath = Path.Combine(opts.PluginDataDir, "config.json");
                if (File.Exists(cfgPath))
                    ApplyHudConfigFromJson(opts, File.ReadAllText(cfgPath, Encoding.UTF8));
            }
            catch { }
        }

        internal static void ApplyHudConfigFromJson(HostOptions opts, string raw)
        {
            if (opts == null || string.IsNullOrWhiteSpace(raw)) return;
            try
            {
                Dictionary<string, object> root = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(raw);
                object hudObj;
                if (root == null || !root.TryGetValue("hud", out hudObj) || hudObj == null) return;
                Dictionary<string, object> hud = hudObj as Dictionary<string, object>;
                if (hud == null) return;

                object valObj;
                if (hud.TryGetValue("viewMode", out valObj) && valObj != null)
                    opts.ViewMode = HudWindow.NormalizeViewMode(Convert.ToString(valObj, CultureInfo.InvariantCulture));
                if (hud.TryGetValue("alwaysOnTop", out valObj) && valObj is bool)
                    opts.AlwaysOnTop = (bool)valObj;
                if (hud.TryGetValue("edgeAutoHide", out valObj) && valObj is bool)
                    opts.EdgeAutoHide = (bool)valObj;
                if (hud.TryGetValue("edgeDock", out valObj) && valObj != null)
                    opts.EdgeDock = opts.EdgeAutoHide ? HudWindow.NormalizeEdgeDock(Convert.ToString(valObj, CultureInfo.InvariantCulture)) : "none";
                if (hud.TryGetValue("anchorCorner", out valObj) && valObj != null)
                    opts.AnchorCorner = HudWindow.NormalizeAnchor(Convert.ToString(valObj, CultureInfo.InvariantCulture));

                int? sw = TryReadCoord(hud, "width");
                if (sw.HasValue && sw.Value >= HudWindow.MinStackLogicalWidth && sw.Value <= 960)
                    opts.SavedStackWidth = sw.Value;

                int? sh = TryReadCoord(hud, "customHeight");
                if (sh.HasValue && sh.Value >= HudWindow.MinStackLogicalHeight && sh.Value <= 4096)
                    opts.SavedCustomHeight = sh.Value;

                int? sx = TryReadCoord(hud, "x"), sy = TryReadCoord(hud, "y");
                if (sx.HasValue && sy.HasValue
                    && HudWindow.IsValidLogicalCoord(sx.Value)
                    && HudWindow.IsValidLogicalCoord(sy.Value))
                {
                    opts.InitialLogicalX = sx;
                    opts.InitialLogicalY = sy;
                }

                int? px = TryReadCoord(hud, "physX"), py = TryReadCoord(hud, "physY");
                if (px.HasValue && py.HasValue
                    && HudWindow.IsValidPhysicalCoord(px.Value)
                    && HudWindow.IsValidPhysicalCoord(py.Value))
                {
                    opts.InitialPhysicalX = px;
                    opts.InitialPhysicalY = py;
                }

                object topoObj;
                if (hud.TryGetValue("positionsByTopology", out topoObj) && topoObj != null)
                {
                    opts.PositionsByTopology = DisplayTopology.ParsePositionsByTopology(topoObj);
                }
            }
            catch { }
        }

        private static int? TryReadCoord(Dictionary<string, object> dict, string key)
        {
            object val;
            if (!dict.TryGetValue(key, out val) || val == null) return null;
            try
            {
                double d = Convert.ToDouble(val, CultureInfo.InvariantCulture);
                if (!double.IsNaN(d) && !double.IsInfinity(d)) return (int)Math.Round(d);
            }
            catch { }
            return null;
        }

        private static string NextStringArg(string[] args, ref int idx, string inlineVal)
        {
            if (inlineVal != null) return inlineVal;
            return (idx + 1 < args.Length) ? args[++idx] : string.Empty;
        }

        private static int ParseIntArg(string[] args, ref int idx, string inlineVal, int fallback)
        {
            int v;
            return int.TryParse(NextStringArg(args, ref idx, inlineVal), NumberStyles.Integer, CultureInfo.InvariantCulture, out v) ? v : fallback;
        }

        private static int? ParseNullableIntArg(string[] args, ref int idx, string inlineVal, int? fallback)
        {
            int v;
            return int.TryParse(NextStringArg(args, ref idx, inlineVal), NumberStyles.Integer, CultureInfo.InvariantCulture, out v) ? (int?)v : fallback;
        }

        internal static bool IsAllowedLoopbackHttpUrl(string rawUrl)
        {
            if (string.IsNullOrWhiteSpace(rawUrl)) return false;
            Uri uri;
            if (!Uri.TryCreate(rawUrl.Trim(), UriKind.Absolute, out uri) || uri == null) return false;
            if (!string.Equals(uri.Scheme, Uri.UriSchemeHttp, StringComparison.OrdinalIgnoreCase)) return false;
            if (!string.IsNullOrEmpty(uri.UserInfo)) return false;
            if (uri.Port <= 0 || uri.Port > 65535) return false;
            string host = (uri.Host ?? string.Empty).Trim().ToLowerInvariant();
            if (host == "127.0.0.1" || host == "localhost" || host == "[::1]" || host == "::1")
                return true;
            if (uri.HostNameType == UriHostNameType.IPv6)
            {
                System.Net.IPAddress ip;
                if (System.Net.IPAddress.TryParse(uri.DnsSafeHost, out ip)
                    && ip != null
                    && System.Net.IPAddress.IPv6Loopback.Equals(ip))
                {
                    return true;
                }
            }
            return false;
        }
    }
}
