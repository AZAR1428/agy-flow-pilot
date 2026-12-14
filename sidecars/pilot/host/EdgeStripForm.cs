using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Windows.Forms;

namespace AgyFlowPilot
{
    internal sealed class EdgeStripForm : Form
    {
        private readonly Action _onActivatedClick;
        private bool _topMost;
        private NativeMethods.RECT _lastRect;
        private string _lastDock = string.Empty;
        private string _lastVisual = string.Empty;
        private uint _lastDpi;
        private bool _hasRendered;

        public EdgeStripForm(bool topMost, Action onActivatedClick)
        {
            _topMost = topMost;
            _onActivatedClick = onActivatedClick;
            this.Text = "Flow Pilot Edge Strip";
            this.FormBorderStyle = FormBorderStyle.None;
            this.ShowInTaskbar = false;
            this.StartPosition = FormStartPosition.Manual;
            this.AutoScaleMode = AutoScaleMode.None;
            this.Cursor = Cursors.Hand;
            this.Size = new Size(6, 36);
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                cp.ExStyle |= NativeMethods.WS_EX_LAYERED | NativeMethods.WS_EX_TOOLWINDOW | NativeMethods.WS_EX_NOACTIVATE;
                if (_topMost) cp.ExStyle |= NativeMethods.WS_EX_TOPMOST;
                return cp;
            }
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == NativeMethods.WM_MOUSEACTIVATE)
            {
                m.Result = new IntPtr(NativeMethods.MA_NOACTIVATE);
                return;
            }
            if (m.Msg == NativeMethods.WM_DPICHANGED)
            {
                m.Result = IntPtr.Zero;
                return;
            }
            base.WndProc(ref m);
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e != null && e.Button == MouseButtons.Left && _onActivatedClick != null)
            {
                try { _onActivatedClick(); } catch { }
            }
        }

        public bool IsStripVisible
        {
            get { return !IsDisposed && IsHandleCreated && NativeMethods.IsWindowVisible(this.Handle); }
        }

        public bool TryGetScreenRect(out NativeMethods.RECT rect)
        {
            if (!IsDisposed && IsHandleCreated && NativeMethods.GetWindowRect(this.Handle, out rect))
                return true;
            rect = _lastRect;
            return _hasRendered && rect.Width > 0 && rect.Height > 0;
        }

        public void SetTopMost(bool topMost)
        {
            _topMost = topMost;
            if (!IsDisposed && IsHandleCreated)
            {
                NativeMethods.SetWindowPos(
                    this.Handle,
                    topMost ? NativeMethods.HWND_TOPMOST : NativeMethods.HWND_NOTOPMOST,
                    0, 0, 0, 0,
                    NativeMethods.SWP_NOMOVE | NativeMethods.SWP_NOSIZE | NativeMethods.SWP_NOACTIVATE | NativeMethods.SWP_NOOWNERZORDER);
            }
        }

        public bool ForceReassertTopMost()
        {
            _topMost = true;
            if (!IsDisposed && IsHandleCreated && NativeMethods.IsWindowVisible(this.Handle))
            {
                bool hadStyle = NativeMethods.HasTopMostExStyle(this.Handle);
                return NativeMethods.ForceReassertTopMost(this.Handle, hadStyle);
            }
            return false;
        }

        public void BringAboveOwner(bool topMost)
        {
            _topMost = topMost;
            if (!IsDisposed && IsHandleCreated && NativeMethods.IsWindowVisible(this.Handle))
            {
                NativeMethods.SetWindowPos(
                    this.Handle,
                    topMost ? NativeMethods.HWND_TOPMOST : IntPtr.Zero,
                    0, 0, 0, 0,
                    NativeMethods.SWP_NOMOVE | NativeMethods.SWP_NOSIZE | NativeMethods.SWP_NOACTIVATE | NativeMethods.SWP_NOOWNERZORDER);
            }
        }

        public void HideStrip()
        {
            if (!IsDisposed && IsHandleCreated && NativeMethods.IsWindowVisible(this.Handle))
            {
                NativeMethods.ShowWindow(this.Handle, NativeMethods.SW_HIDE);
            }
        }

        public void ShowOrUpdate(NativeMethods.RECT rect, string dock, string visualState, uint dpi, bool topMost)
        {
            if (IsDisposed) return;
            if (!IsHandleCreated) this.CreateHandle();
            if (!IsHandleCreated || this.Handle == IntPtr.Zero) return;

            int w = Math.Max(4, rect.Width);
            int h = Math.Max(24, rect.Height);
            NativeMethods.RECT normRect = new NativeMethods.RECT { Left = rect.Left, Top = rect.Top, Right = rect.Left + w, Bottom = rect.Top + h };
            string normDock = string.Equals(dock, "left", StringComparison.OrdinalIgnoreCase) ? "left" : "right";
            string normVis = NormalizeVisualState(visualState);
            uint safeDpi = dpi >= 72 ? dpi : 96u;
            bool needPaint = !_hasRendered
                || normRect.Width != _lastRect.Width
                || normRect.Height != _lastRect.Height
                || !string.Equals(normDock, _lastDock, StringComparison.Ordinal)
                || !string.Equals(normVis, _lastVisual, StringComparison.Ordinal)
                || safeDpi != _lastDpi;
            bool needMove = !_hasRendered
                || normRect.Left != _lastRect.Left
                || normRect.Top != _lastRect.Top;

            if (needPaint)
            {
                RenderLayeredBitmap(normRect, normDock, normVis, safeDpi);
                _lastRect = normRect;
                _lastDock = normDock;
                _lastVisual = normVis;
                _lastDpi = safeDpi;
                _hasRendered = true;
            }
            else if (needMove)
            {
                NativeMethods.SetWindowPos(
                    this.Handle,
                    topMost ? NativeMethods.HWND_TOPMOST : IntPtr.Zero,
                    normRect.Left, normRect.Top, 0, 0,
                    NativeMethods.SWP_NOSIZE | (topMost ? 0u : NativeMethods.SWP_NOZORDER) | NativeMethods.SWP_NOACTIVATE | NativeMethods.SWP_NOOWNERZORDER);
                _lastRect = normRect;
            }

            _topMost = topMost;
            if (!NativeMethods.IsWindowVisible(this.Handle))
            {
                NativeMethods.ShowWindow(this.Handle, NativeMethods.SW_SHOWNA);
            }
            NativeMethods.SetWindowPos(
                this.Handle,
                topMost ? NativeMethods.HWND_TOPMOST : IntPtr.Zero,
                0, 0, 0, 0,
                NativeMethods.SWP_NOMOVE | NativeMethods.SWP_NOSIZE | NativeMethods.SWP_NOACTIVATE | NativeMethods.SWP_NOOWNERZORDER);
        }

        internal static string NormalizeVisualState(string raw)
        {
            if (string.IsNullOrWhiteSpace(raw)) return "idle";
            string s = raw.Trim().ToLowerInvariant();
            if (s == "alert" || s == "approval" || s == "offline" || s == "running" || s == "idle") return s;
            return "idle";
        }

        internal static Color ResolveStripFillColor(string visualState)
        {
            string norm = NormalizeVisualState(visualState);
            if (string.Equals(norm, "alert", StringComparison.Ordinal))
                return Color.FromArgb(255, 225, 29, 72);
            if (string.Equals(norm, "approval", StringComparison.Ordinal))
                return Color.FromArgb(255, 245, 158, 11);
            if (string.Equals(norm, "offline", StringComparison.Ordinal))
                return Color.FromArgb(255, 180, 83, 9);
            if (string.Equals(norm, "running", StringComparison.Ordinal))
                return Color.FromArgb(255, 43, 68, 255);
            return Color.FromArgb(148, 43, 68, 255);
        }

        internal static Bitmap CreateStripBitmap(int width, int height, string dock, string visualState, uint dpi)
        {
            int w = Math.Max(4, width);
            int h = Math.Max(24, height);
            double scale = (dpi >= 72 ? dpi : 96u) / 96.0;
            float r = (float)Math.Max(2.0, Math.Min(w, Math.Min(h / 2.0, 6.0 * scale)));
            float d = r * 2.0f;
            string normDock = string.Equals(dock, "left", StringComparison.OrdinalIgnoreCase) ? "left" : "right";

            Bitmap bmp = new Bitmap(w, h, PixelFormat.Format32bppPArgb);
            try
            {
                using (Graphics g = Graphics.FromImage(bmp))
                {
                    g.SmoothingMode = SmoothingMode.AntiAlias;
                    g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                    g.Clear(Color.Transparent);

                    using (GraphicsPath path = new GraphicsPath())
                    {
                        if (normDock == "left")
                        {
                            path.AddLine(0f, 0f, w - r, 0f);
                            path.AddArc(w - d, 0f, d, d, 270f, 90f);
                            path.AddLine(w, r, w, h - r);
                            path.AddArc(w - d, h - d, d, d, 0f, 90f);
                            path.AddLine(w - r, h, 0f, h);
                            path.CloseFigure();
                        }
                        else
                        {
                            path.AddArc(0f, 0f, d, d, 180f, 90f);
                            path.AddLine(r, 0f, w, 0f);
                            path.AddLine(w, 0f, w, h);
                            path.AddLine(w, h, r, h);
                            path.AddArc(0f, h - d, d, d, 90f, 90f);
                            path.CloseFigure();
                        }

                        using (SolidBrush fill = new SolidBrush(ResolveStripFillColor(visualState)))
                        {
                            g.FillPath(fill, path);
                        }

                        g.SetClip(path);
                        using (Pen hiPen = new Pen(Color.FromArgb(107, 255, 255, 255), Math.Max(1.0f, (float)scale)))
                        {
                            float hiX = (normDock == "left") ? (w - 0.5f) : 0.5f;
                            g.DrawLine(hiPen, hiX, 0f, hiX, h);
                        }
                    }
                }
                return bmp;
            }
            catch
            {
                bmp.Dispose();
                throw;
            }
        }

        private void RenderLayeredBitmap(NativeMethods.RECT rect, string dock, string visualState, uint dpi)
        {
            int w = Math.Max(4, rect.Width);
            int h = Math.Max(24, rect.Height);
            using (Bitmap bmp = CreateStripBitmap(w, h, dock, visualState, dpi))
            {
                IntPtr screenDc = NativeMethods.GetDC(IntPtr.Zero);
                if (screenDc == IntPtr.Zero) return;
                IntPtr memDc = IntPtr.Zero;
                IntPtr hBmp = IntPtr.Zero;
                IntPtr oldBmp = IntPtr.Zero;
                try
                {
                    memDc = NativeMethods.CreateCompatibleDC(screenDc);
                    hBmp = bmp.GetHbitmap(Color.FromArgb(0));
                    oldBmp = NativeMethods.SelectObject(memDc, hBmp);

                    NativeMethods.POINT dstPt = new NativeMethods.POINT { X = rect.Left, Y = rect.Top };
                    NativeMethods.SIZE size = new NativeMethods.SIZE { cx = w, cy = h };
                    NativeMethods.POINT srcPt = new NativeMethods.POINT { X = 0, Y = 0 };
                    NativeMethods.BLENDFUNCTION blend = new NativeMethods.BLENDFUNCTION
                    {
                        BlendOp = NativeMethods.AC_SRC_OVER,
                        BlendFlags = 0,
                        SourceConstantAlpha = 255,
                        AlphaFormat = NativeMethods.AC_SRC_ALPHA
                    };
                    NativeMethods.UpdateLayeredWindow(
                        this.Handle, screenDc, ref dstPt, ref size, memDc, ref srcPt, 0, ref blend, NativeMethods.ULW_ALPHA);
                }
                finally
                {
                    if (oldBmp != IntPtr.Zero && memDc != IntPtr.Zero) NativeMethods.SelectObject(memDc, oldBmp);
                    if (hBmp != IntPtr.Zero) NativeMethods.DeleteObject(hBmp);
                    if (memDc != IntPtr.Zero) NativeMethods.DeleteDC(memDc);
                    NativeMethods.ReleaseDC(IntPtr.Zero, screenDc);
                }
            }
        }
    }
}
