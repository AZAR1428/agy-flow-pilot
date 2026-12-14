using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;

namespace AgyFlowPilot
{
    internal sealed class TopologyPosition
    {
        public int Left;
        public int Top;
        public string Dock = "none";
        public int? Width;
        public int? Height;
        public string AnchorCorner = "top-right";
        public long UpdatedAtMs;

        public TopologyPosition Clone()
        {
            return new TopologyPosition
            {
                Left = this.Left,
                Top = this.Top,
                Dock = this.Dock,
                Width = this.Width,
                Height = this.Height,
                AnchorCorner = this.AnchorCorner,
                UpdatedAtMs = this.UpdatedAtMs
            };
        }

        public Dictionary<string, object> ToDictionary()
        {
            Dictionary<string, object> d = new Dictionary<string, object>();
            d["left"] = Left;
            d["top"] = Top;
            d["dock"] = HudWindow.NormalizeEdgeDock(Dock);
            if (Width.HasValue) d["width"] = Width.Value;
            if (Height.HasValue) d["height"] = Height.Value;
            d["anchorCorner"] = HudWindow.NormalizeAnchor(AnchorCorner);
            if (UpdatedAtMs > 0) d["updatedAtMs"] = UpdatedAtMs;
            return d;
        }

        public static TopologyPosition FromDictionary(Dictionary<string, object> dict)
        {
            if (dict == null) return null;
            int? left = TryReadInt(dict, "left", "Left", "physX", "x");
            int? top = TryReadInt(dict, "top", "Top", "physY", "y");
            if (!left.HasValue || !top.HasValue) return null;
            if (!HudWindow.IsValidPhysicalCoord(left.Value) || !HudWindow.IsValidPhysicalCoord(top.Value)) return null;

            TopologyPosition pos = new TopologyPosition();
            pos.Left = left.Value;
            pos.Top = top.Value;
            pos.Dock = HudWindow.NormalizeEdgeDock(TryReadString(dict, "dock", "Dock", "edgeDock"));
            pos.AnchorCorner = HudWindow.NormalizeAnchor(TryReadString(dict, "anchorCorner", "AnchorCorner", "anchor"));

            int? w = TryReadInt(dict, "width", "Width");
            if (w.HasValue && w.Value >= HudWindow.MinStackLogicalWidth && w.Value <= 960)
                pos.Width = w.Value;

            int? h = TryReadInt(dict, "height", "Height", "customHeight");
            if (h.HasValue && h.Value >= HudWindow.MinStackLogicalHeight && h.Value <= 4096)
                pos.Height = h.Value;

            long? ts = TryReadLong(dict, "updatedAtMs", "UpdatedAtMs", "updatedAt");
            pos.UpdatedAtMs = ts.HasValue && ts.Value > 0 ? ts.Value : 0L;
            return pos;
        }

        private static string TryReadString(Dictionary<string, object> dict, params string[] keys)
        {
            for (int i = 0; i < keys.Length; i++)
            {
                object val;
                if (dict.TryGetValue(keys[i], out val) && val != null)
                {
                    string s = Convert.ToString(val, CultureInfo.InvariantCulture);
                    if (!string.IsNullOrEmpty(s)) return s;
                }
            }
            return null;
        }

        private static int? TryReadInt(Dictionary<string, object> dict, params string[] keys)
        {
            for (int i = 0; i < keys.Length; i++)
            {
                object val;
                if (dict.TryGetValue(keys[i], out val) && val != null)
                {
                    try
                    {
                        double d = Convert.ToDouble(val, CultureInfo.InvariantCulture);
                        if (!double.IsNaN(d) && !double.IsInfinity(d))
                            return (int)Math.Round(d);
                    }
                    catch { }
                }
            }
            return null;
        }

        private static long? TryReadLong(Dictionary<string, object> dict, params string[] keys)
        {
            for (int i = 0; i < keys.Length; i++)
            {
                object val;
                if (dict.TryGetValue(keys[i], out val) && val != null)
                {
                    try
                    {
                        double d = Convert.ToDouble(val, CultureInfo.InvariantCulture);
                        if (!double.IsNaN(d) && !double.IsInfinity(d))
                            return (long)Math.Round(d);
                    }
                    catch { }
                }
            }
            return null;
        }
    }

    internal sealed class DisplayChangeDebouncer
    {
        private bool _pending;
        private DateTime _lastTriggerUtc = DateTime.MinValue;
        private string _lastReason = string.Empty;

        public bool Pending { get { return _pending; } }
        public DateTime LastTriggerUtc { get { return _lastTriggerUtc; } }
        public string LastReason { get { return _lastReason; } }

        public void RecordEvent(string reason, DateTime utcNow)
        {
            _pending = true;
            _lastTriggerUtc = utcNow;
            _lastReason = string.IsNullOrEmpty(reason) ? "display_change" : reason;
        }

        public bool IsReady(DateTime utcNow)
        {
            if (!_pending) return false;
            return (utcNow - _lastTriggerUtc).TotalMilliseconds >= DisplayTopology.DisplayChangeDebounceMs;
        }

        public void Consume()
        {
            _pending = false;
        }
    }

    internal static class DisplayTopology
    {
        public const int MaxSavedTopologies = 16;
        public const int DisplayChangeDebounceMs = 1500;

        private static readonly DateTime UnixEpochUtc = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);
        private static readonly object _configIoLock = new object();

        public static long UtcNowUnixMs()
        {
            return (long)(DateTime.UtcNow - UnixEpochUtc).TotalMilliseconds;
        }

        public static string ComputeFingerprint(NativeMethods.MonitorDisplayInfo[] monitors)
        {
            if (monitors == null || monitors.Length == 0) return "0|";

            NativeMethods.MonitorDisplayInfo[] sorted = new NativeMethods.MonitorDisplayInfo[monitors.Length];
            Array.Copy(monitors, sorted, monitors.Length);
            Array.Sort(sorted, CompareMonitorDisplayInfo);

            StringBuilder sb = new StringBuilder(64);
            sb.Append(sorted.Length.ToString(CultureInfo.InvariantCulture));
            sb.Append('|');
            for (int i = 0; i < sorted.Length; i++)
            {
                if (i > 0) sb.Append(';');
                NativeMethods.MonitorDisplayInfo m = sorted[i];
                uint dpi = (m.Dpi >= 72 && m.Dpi <= 576) ? m.Dpi : 96u;
                sb.AppendFormat(
                    CultureInfo.InvariantCulture,
                    "{0},{1},{2},{3}@{4}",
                    m.MonitorRect.Left,
                    m.MonitorRect.Top,
                    m.MonitorRect.Width,
                    m.MonitorRect.Height,
                    dpi);
            }
            return sb.ToString();
        }

        private static int CompareMonitorDisplayInfo(NativeMethods.MonitorDisplayInfo a, NativeMethods.MonitorDisplayInfo b)
        {
            int c = a.MonitorRect.Left.CompareTo(b.MonitorRect.Left);
            if (c != 0) return c;
            c = a.MonitorRect.Top.CompareTo(b.MonitorRect.Top);
            if (c != 0) return c;
            c = a.MonitorRect.Width.CompareTo(b.MonitorRect.Width);
            if (c != 0) return c;
            c = a.MonitorRect.Height.CompareTo(b.MonitorRect.Height);
            if (c != 0) return c;
            uint dpiA = (a.Dpi >= 72 && a.Dpi <= 576) ? a.Dpi : 96u;
            uint dpiB = (b.Dpi >= 72 && b.Dpi <= 576) ? b.Dpi : 96u;
            return dpiA.CompareTo(dpiB);
        }

        public static Dictionary<string, TopologyPosition> ParsePositionsByTopology(object rawObj)
        {
            Dictionary<string, TopologyPosition> result = new Dictionary<string, TopologyPosition>(StringComparer.Ordinal);
            Dictionary<string, object> map = rawObj as Dictionary<string, object>;
            if (map == null || map.Count == 0) return result;

            long fallbackSeq = 1L;
            foreach (KeyValuePair<string, object> kv in map)
            {
                if (string.IsNullOrWhiteSpace(kv.Key)) continue;
                Dictionary<string, object> entryDict = kv.Value as Dictionary<string, object>;
                if (entryDict == null) continue;
                TopologyPosition parsed = TopologyPosition.FromDictionary(entryDict);
                if (parsed == null) continue;
                if (parsed.UpdatedAtMs <= 0) parsed.UpdatedAtMs = fallbackSeq++;
                result[kv.Key.Trim()] = parsed;
            }
            EnforceLruCap(result, MaxSavedTopologies);
            return result;
        }

        public static Dictionary<string, TopologyPosition> CloneMap(Dictionary<string, TopologyPosition> source)
        {
            Dictionary<string, TopologyPosition> copy = new Dictionary<string, TopologyPosition>(StringComparer.Ordinal);
            if (source == null) return copy;
            foreach (KeyValuePair<string, TopologyPosition> kv in source)
            {
                if (!string.IsNullOrWhiteSpace(kv.Key) && kv.Value != null)
                    copy[kv.Key] = kv.Value.Clone();
            }
            EnforceLruCap(copy, MaxSavedTopologies);
            return copy;
        }

        public static void UpsertPosition(
            Dictionary<string, TopologyPosition> map,
            string fingerprint,
            TopologyPosition position,
            int maxEntries = MaxSavedTopologies)
        {
            if (map == null || string.IsNullOrWhiteSpace(fingerprint) || position == null) return;
            if (!HudWindow.IsValidPhysicalCoord(position.Left) || !HudWindow.IsValidPhysicalCoord(position.Top)) return;

            TopologyPosition copy = position.Clone();
            if (copy.UpdatedAtMs <= 0) copy.UpdatedAtMs = UtcNowUnixMs();
            map[fingerprint.Trim()] = copy;
            EnforceLruCap(map, maxEntries > 0 ? maxEntries : MaxSavedTopologies);
        }

        public static void EnforceLruCap(Dictionary<string, TopologyPosition> map, int maxEntries)
        {
            if (map == null || maxEntries <= 0 || map.Count <= maxEntries) return;

            List<KeyValuePair<string, TopologyPosition>> items = new List<KeyValuePair<string, TopologyPosition>>(map);
            items.Sort(delegate(KeyValuePair<string, TopologyPosition> a, KeyValuePair<string, TopologyPosition> b)
            {
                long tsA = a.Value != null ? a.Value.UpdatedAtMs : 0L;
                long tsB = b.Value != null ? b.Value.UpdatedAtMs : 0L;
                int c = tsA.CompareTo(tsB);
                if (c != 0) return c;
                return string.CompareOrdinal(a.Key, b.Key);
            });

            int removeCount = items.Count - maxEntries;
            for (int i = 0; i < removeCount; i++)
            {
                map.Remove(items[i].Key);
            }
        }

        public static Dictionary<string, object> SerializePositionsByTopology(Dictionary<string, TopologyPosition> map)
        {
            Dictionary<string, object> outDict = new Dictionary<string, object>();
            if (map == null || map.Count == 0) return outDict;
            foreach (KeyValuePair<string, TopologyPosition> kv in map)
            {
                if (!string.IsNullOrWhiteSpace(kv.Key) && kv.Value != null)
                {
                    outDict[kv.Key] = kv.Value.ToDictionary();
                }
            }
            return outDict;
        }

        public static bool TryPersistHudBoundsAndTopology(
            string pluginDataDir,
            int physX,
            int physY,
            int logicalX,
            int logicalY,
            string edgeDock,
            string anchorCorner,
            Dictionary<string, TopologyPosition> positionsByTopology)
        {
            if (string.IsNullOrWhiteSpace(pluginDataDir)) return false;
            try
            {
                lock (_configIoLock)
                {
                    Directory.CreateDirectory(pluginDataDir);
                    string cfgPath = Path.Combine(pluginDataDir, "config.json");
                    JavaScriptSerializer ser = new JavaScriptSerializer();
                    Dictionary<string, object> root = null;

                    if (File.Exists(cfgPath))
                    {
                        try
                        {
                            string existing;
                            using (FileStream fs = new FileStream(cfgPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                            using (StreamReader sr = new StreamReader(fs, Encoding.UTF8))
                            {
                                existing = sr.ReadToEnd();
                            }
                            if (!string.IsNullOrWhiteSpace(existing))
                            {
                                root = ser.Deserialize<Dictionary<string, object>>(existing);
                            }
                        }
                        catch { root = null; }
                    }

                    if (root == null) root = new Dictionary<string, object>();

                    Dictionary<string, object> hud = null;
                    object hudObj;
                    if (root.TryGetValue("hud", out hudObj))
                    {
                        hud = hudObj as Dictionary<string, object>;
                    }
                    if (hud == null)
                    {
                        hud = new Dictionary<string, object>();
                        root["hud"] = hud;
                    }

                    hud["x"] = logicalX;
                    hud["y"] = logicalY;
                    hud["physX"] = physX;
                    hud["physY"] = physY;
                    hud["edgeDock"] = HudWindow.NormalizeEdgeDock(edgeDock);
                    hud["anchorCorner"] = HudWindow.NormalizeAnchor(anchorCorner);
                    hud["positionsByTopology"] = SerializePositionsByTopology(positionsByTopology);

                    string jsonOut = ser.Serialize(root);
                    string tmpPath = cfgPath + ".tmp." + System.Diagnostics.Process.GetCurrentProcess().Id.ToString(CultureInfo.InvariantCulture);
                    File.WriteAllText(tmpPath, jsonOut, new UTF8Encoding(false));
                    try
                    {
                        File.Copy(tmpPath, cfgPath, true);
                    }
                    finally
                    {
                        try { if (File.Exists(tmpPath)) File.Delete(tmpPath); } catch { }
                    }
                    return true;
                }
            }
            catch
            {
                return false;
            }
        }
    }
}
