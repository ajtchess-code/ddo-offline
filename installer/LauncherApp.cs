// Dungeons & Dragons Online — Offline Edition Native Launcher & Auto-Patcher (GPL-3.0)
// Pure .NET WinForms executable — zero PowerShell, instant startup, exact native DDO layout
// rendered from the player's own local `<DDO>\themes\DDO\` artwork at runtime.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;

[assembly: AssemblyTitle("DDO Offline Launcher")]
[assembly: AssemblyDescription("Native DDO-styled launcher and GitHub auto-patcher for Dungeons & Dragons Online - Offline Edition")]
[assembly: AssemblyCompany("DDO Offline Open-Source Contributors")]
[assembly: AssemblyProduct("Dungeons & Dragons Online - Offline Edition")]
[assembly: AssemblyCopyright("GNU General Public License v3.0 (GPL-3.0-or-later)")]
[assembly: AssemblyVersion("0.2.2.0")]
[assembly: AssemblyFileVersion("0.2.2.0")]

namespace DdoOfflineLauncher
{
    internal static class NativeWin
    {
        [DllImport("user32.dll")] public static extern bool ReleaseCapture();
        [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr hWnd, int Msg, int wParam, int lParam);
    }

    internal sealed class WorldItem
    {
        public string Display;
        public string LastPlayed;
        public string Slug;
    }

    internal sealed class PatchRow
    {
        public string Task;
        public string Status;
        public int Pct;
        public bool Done;
        public bool Active;
    }

    /// <summary>
    /// Replaces the "ONLINE" wordmark in the player's own DDO artwork with "OFFLINE" at runtime.
    /// The old word is covered with texture sampled from right next to it (leather / stone), then
    /// "OFFLINE" is drawn as a path fitted to the same box with the original's metal gradient,
    /// dark outline and drop shadow, so it reads as part of the logo rather than a pasted label.
    /// </summary>
    internal static class Wordmark
    {
        public static void Patch(Bitmap bmp, Rectangle word, Rectangle texture, int growX,
                                 Color top, Color mid, Color bottom, Color outline)
        {
            var cover = Rectangle.Intersect(new Rectangle(word.X - growX - 2, word.Y - 2, word.Width + 2 * growX + 4, word.Height + 4),
                                            new Rectangle(0, 0, bmp.Width, bmp.Height));
            texture = Rectangle.Intersect(texture, new Rectangle(0, 0, bmp.Width, bmp.Height));
            if (cover.Width <= 0 || texture.Width <= 0 || texture.Height <= 0) return;

            // 1) Cover the old word with hash-scattered texture samples (no visible tiling), feathered at the edges.
            var src = (Bitmap)bmp.Clone();
            for (int y = cover.Top; y < cover.Bottom; y++)
            {
                int ty = texture.Y + (int)((long)(y - cover.Top) * texture.Height / Math.Max(1, cover.Height));
                for (int x = cover.Left; x < cover.Right; x++)
                {
                    uint h = (uint)(x * 73856093) ^ (uint)(y * 19349663);
                    h ^= h >> 13; h *= 0x5bd1e995; h ^= h >> 15;
                    int tx = texture.X + (int)(h % (uint)texture.Width);
                    int tyj = Math.Min(texture.Bottom - 1, Math.Max(texture.Y, ty + (int)((h >> 8) % 3) - 1));
                    Color t = src.GetPixel(tx, tyj);
                    int edge = Math.Min(Math.Min(x - cover.Left, cover.Right - 1 - x), Math.Min(y - cover.Top, cover.Bottom - 1 - y));
                    double a = edge >= 3 ? 1.0 : (edge + 1) / 4.0;
                    Color o = src.GetPixel(x, y);
                    bmp.SetPixel(x, y, Color.FromArgb(
                        (int)(o.R + (t.R - o.R) * a), (int)(o.G + (t.G - o.G) * a), (int)(o.B + (t.B - o.B) * a)));
                }
            }
            src.Dispose();

            // 2) Draw "OFFLINE" fitted to the original word's box (one letter wider, kept inside the cover).
            var target = new RectangleF(word.X - growX, word.Y, word.Width + 2 * growX, word.Height);
            using (var g = Graphics.FromImage(bmp))
            using (var path = new GraphicsPath())
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                FontFamily fam;
                try { fam = new FontFamily("Georgia"); } catch { fam = FontFamily.GenericSerif; }
                path.AddString("OFFLINE", fam, (int)FontStyle.Bold, 100f, new PointF(0, 0), StringFormat.GenericTypographic);
                RectangleF b = path.GetBounds();
                using (var m = new Matrix())
                {
                    m.Translate(target.X, target.Y);
                    m.Scale(target.Width / b.Width, target.Height / b.Height);
                    m.Translate(-b.X, -b.Y);
                    path.Transform(m);
                }
                using (var shadow = (GraphicsPath)path.Clone())
                using (var sm = new Matrix())
                {
                    sm.Translate(1.2f, 1.4f);
                    shadow.Transform(sm);
                    using (var sb = new SolidBrush(Color.FromArgb(200, 0, 0, 0))) g.FillPath(sb, shadow);
                }
                // Dark rim behind the letters (like the embossed original), then the metal fill,
                // stroked once with the same gradient so thin serif strokes stay bold at small sizes.
                using (var rim = new Pen(outline, 2.4f) { LineJoin = LineJoin.Round })
                    g.DrawPath(rim, path);
                using (var br = new LinearGradientBrush(new RectangleF(target.X, target.Y - 1, target.Width, target.Height + 2), top, bottom, 90f))
                {
                    var blend = new ColorBlend(3);
                    blend.Colors = new[] { top, mid, bottom };
                    blend.Positions = new[] { 0f, 0.55f, 1f };
                    br.InterpolationColors = blend;
                    g.FillPath(br, path);
                    using (var thick = new Pen(br, 0.9f) { LineJoin = LineJoin.Round })
                        g.DrawPath(thick, path);
                }
            }
        }
    }

    /// <summary>Colours and fonts from the official launcher stylesheet (en\DDO.qss).</summary>
    internal static class DdoTheme
    {
        public static readonly Color MenuBack = Color.FromArgb(0x33, 0x33, 0x33);      // QMenu::item
        public static readonly Color MenuHover = Color.FromArgb(0x65, 0x43, 0x21);     // QMenu::item:selected
        public static readonly Color ScrollTrack = Color.FromArgb(0x39, 0x0A, 0x02);   // QScrollBar background
        public static readonly Color ScrollBorder = Color.FromArgb(0x36, 0x36, 0x36);
        public static readonly Color WorldSelected = Color.FromArgb(0x00, 0x64, 0x00); // #treWorldSelection::item:selected
        public static readonly Color StatusUp = Color.FromArgb(0x55, 0xAA, 0x00);      // "UP" label
        public static readonly Color StatusDown = Color.FromArgb(0xE0, 0x20, 0x20);
        public static readonly Color NewsTitle = Color.FromArgb(0xEE, 0xD3, 0x17);     // .launcherNewsItemTitle
        public static readonly Color Gold = Color.FromArgb(255, 209, 0);
        public static readonly Font Ui = new Font("Tahoma", 8.25f, FontStyle.Regular);
        public static readonly Font UiBold = new Font("Tahoma", 8.25f, FontStyle.Bold);

        private static System.Drawing.Text.PrivateFontCollection fonts;
        private static FontFamily buttonFamily;

        /// <summary>The launcher's own button font (en\ButtonFont.en.ttf), else Georgia.</summary>
        public static Font ButtonFont(string ddoDir, float size)
        {
            if (buttonFamily == null)
            {
                try
                {
                    string ttf = string.IsNullOrEmpty(ddoDir) ? "" : Path.Combine(ddoDir, @"en\ButtonFont.en.ttf");
                    if (File.Exists(ttf))
                    {
                        fonts = new System.Drawing.Text.PrivateFontCollection();
                        fonts.AddFontFile(ttf);
                        if (fonts.Families.Length > 0) buttonFamily = fonts.Families[0];
                    }
                }
                catch { }
                if (buttonFamily == null) buttonFamily = new FontFamily("Georgia");
            }
            FontStyle st = buttonFamily.IsStyleAvailable(FontStyle.Regular) ? FontStyle.Regular : FontStyle.Bold;
            return new Font(buttonFamily, size, st, GraphicsUnit.Point);
        }
    }

    /// <summary>The official QMenu look: black menu, #333333 items, #654321 + yellow text on hover.</summary>
    internal sealed class DdoMenuRenderer : ToolStripProfessionalRenderer
    {
        protected override void OnRenderToolStripBackground(ToolStripRenderEventArgs e)
        {
            e.Graphics.Clear(Color.Black);
        }

        protected override void OnRenderToolStripBorder(ToolStripRenderEventArgs e)
        {
            using (var p = new Pen(Color.Black)) e.Graphics.DrawRectangle(p, 0, 0, e.ToolStrip.Width - 1, e.ToolStrip.Height - 1);
        }

        protected override void OnRenderImageMargin(ToolStripRenderEventArgs e) { }

        protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs e)
        {
            var r = new Rectangle(1, 0, e.Item.Width - 2, e.Item.Height);
            bool hot = e.Item.Selected && e.Item.Enabled;
            using (var b = new SolidBrush(hot ? DdoTheme.MenuHover : DdoTheme.MenuBack)) e.Graphics.FillRectangle(b, r);
            using (var p = new Pen(Color.Black)) e.Graphics.DrawRectangle(p, r.X, r.Y, r.Width - 1, r.Height - 1);
        }

        protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e)
        {
            e.TextColor = !e.Item.Enabled ? Color.Gray : (e.Item.Selected ? Color.Yellow : Color.White);
            base.OnRenderItemText(e);
        }

        protected override void OnRenderItemCheck(ToolStripItemImageRenderEventArgs e)
        {
            var r = e.ImageRectangle;
            using (var b = new SolidBrush(Color.Gray)) e.Graphics.FillRectangle(b, r.X + 2, r.Y + 2, r.Width - 4, r.Height - 4);
            using (var p = new Pen(Color.Yellow, 2f)) e.Graphics.DrawLines(p, new[] {
                new Point(r.X + 4, r.Y + r.Height / 2), new Point(r.X + r.Width / 2 - 1, r.Bottom - 5), new Point(r.Right - 4, r.Y + 4) });
        }

        protected override void OnRenderSeparator(ToolStripSeparatorRenderEventArgs e)
        {
            e.Graphics.Clear(Color.Black);
            using (var p = new Pen(DdoTheme.ScrollBorder)) e.Graphics.DrawLine(p, 4, e.Item.Height / 2, e.Item.Width - 4, e.Item.Height / 2);
        }

        public static ContextMenuStrip MakeMenu()
        {
            var m = new ContextMenuStrip
            {
                Renderer = new DdoMenuRenderer(),
                ShowImageMargin = false,
                ShowCheckMargin = true,
                BackColor = Color.Black,
                ForeColor = Color.White,
                Font = DdoTheme.Ui,
                Padding = new Padding(0)
            };
            m.ItemAdded += (s, e) =>
            {
                if (e.Item is ToolStripMenuItem) e.Item.Padding = new Padding(20, 2, 20, 2);
            };
            return m;
        }
    }

    /// <summary>Vertical scrollbar painted like the launcher's QScrollBar (16px, #390A02 track, #363636 border).</summary>
    internal sealed class DdoScrollBar : Control
    {
        public int Maximum;      // number of items (or lines)
        public int LargeChange;  // visible items
        private int pos;
        public event EventHandler ValueChanged;
        private bool dragging;
        private int dragOffset;

        public DdoScrollBar()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
            Width = 16;
            Cursor = Cursors.Default;
        }

        public int MaxValue { get { return Math.Max(0, Maximum - LargeChange); } }

        public int Value
        {
            get { return pos; }
            set
            {
                int v = Math.Max(0, Math.Min(MaxValue, value));
                if (v == pos) return;
                pos = v;
                Invalidate();
                if (ValueChanged != null) ValueChanged(this, EventArgs.Empty);
            }
        }

        public void SetRange(int maximum, int largeChange)
        {
            Maximum = Math.Max(0, maximum);
            LargeChange = Math.Max(1, largeChange);
            if (pos > MaxValue) Value = MaxValue;
            Invalidate();
        }

        private Rectangle Track { get { return new Rectangle(0, Width, Width, Math.Max(0, Height - 2 * Width)); } }

        private Rectangle Thumb
        {
            get
            {
                var t = Track;
                if (Maximum <= LargeChange || t.Height <= 0) return Rectangle.Empty;
                int h = Math.Max(14, t.Height * LargeChange / Maximum);
                int y = t.Y + (t.Height - h) * pos / Math.Max(1, MaxValue);
                return new Rectangle(1, y, Width - 2, h);
            }
        }

        private void DrawArrow(Graphics g, Rectangle r, bool up)
        {
            using (var b = new SolidBrush(Color.FromArgb(24, 24, 24))) g.FillRectangle(b, r);
            using (var p = new Pen(Color.FromArgb(110, 110, 110))) g.DrawRectangle(p, r.X, r.Y, r.Width - 1, r.Height - 1);
            int cx = r.X + r.Width / 2, cy = r.Y + r.Height / 2;
            Point[] tri = up
                ? new[] { new Point(cx - 4, cy + 2), new Point(cx + 4, cy + 2), new Point(cx, cy - 3) }
                : new[] { new Point(cx - 4, cy - 2), new Point(cx + 4, cy - 2), new Point(cx, cy + 3) };
            using (var b = new SolidBrush(Maximum > LargeChange ? Color.FromArgb(200, 200, 200) : Color.FromArgb(90, 90, 90))) g.FillPolygon(b, tri);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            using (var b = new SolidBrush(DdoTheme.ScrollTrack)) g.FillRectangle(b, ClientRectangle);
            using (var p = new Pen(DdoTheme.ScrollBorder)) g.DrawRectangle(p, 0, 0, Width - 1, Height - 1);
            DrawArrow(g, new Rectangle(0, 0, Width, Width), true);
            DrawArrow(g, new Rectangle(0, Height - Width, Width, Width), false);
            var th = Thumb;
            if (!th.IsEmpty)
            {
                using (var b = new LinearGradientBrush(th, Color.FromArgb(120, 44, 24), Color.FromArgb(78, 22, 10), 0f)) g.FillRectangle(b, th);
                using (var p = new Pen(DdoTheme.ScrollBorder)) g.DrawRectangle(p, th.X, th.Y, th.Width - 1, th.Height - 1);
            }
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Y < Width) { Value -= 1; return; }
            if (e.Y >= Height - Width) { Value += 1; return; }
            var th = Thumb;
            if (th.Contains(e.Location)) { dragging = true; dragOffset = e.Y - th.Y; Capture = true; return; }
            Value += e.Y < th.Y ? -LargeChange : LargeChange;
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            if (!dragging) return;
            var t = Track;
            int h = Thumb.Height;
            if (t.Height - h <= 0) return;
            Value = (int)Math.Round((double)(e.Y - dragOffset - t.Y) * MaxValue / (t.Height - h));
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            dragging = false;
            Capture = false;
        }

        protected override void OnMouseWheel(MouseEventArgs e)
        {
            Value -= Math.Sign(e.Delta) * 3;
        }
    }

    internal sealed class DdoListItem
    {
        public string Text;
        public string Right;
        public Color RightColor = Color.White;
        public object Tag;
    }

    /// <summary>The launcher's world list: black rows, header row, #006400 selection, DDO scrollbar.</summary>
    internal sealed class DdoList : Control
    {
        public readonly List<DdoListItem> Items = new List<DdoListItem>();
        public string Header = "";
        public string HeaderRight = "";
        public int RightColumn = 132;
        public int RowHeight = 19;
        public int SelectedIndex = -1;
        public event EventHandler SelectionChanged;
        public event EventHandler ItemActivated;
        private readonly DdoScrollBar bar = new DdoScrollBar();

        public DdoList()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.UserPaint | ControlStyles.ResizeRedraw | ControlStyles.Selectable, true);
            BackColor = Color.Black;
            ForeColor = Color.White;
            Font = DdoTheme.Ui;
            bar.Dock = DockStyle.Right;
            bar.ValueChanged += (s, e) => Invalidate();
            Controls.Add(bar);
        }

        private int VisibleRows { get { return Math.Max(1, (Height - RowHeight - 2) / RowHeight); } }

        public void RefreshItems()
        {
            if (SelectedIndex >= Items.Count) SelectedIndex = Items.Count - 1;
            bar.SetRange(Items.Count, VisibleRows);
            Invalidate();
        }

        public DdoListItem Selected { get { return SelectedIndex >= 0 && SelectedIndex < Items.Count ? Items[SelectedIndex] : null; } }

        public void Select(int idx)
        {
            idx = Math.Max(-1, Math.Min(Items.Count - 1, idx));
            if (idx == SelectedIndex) return;
            SelectedIndex = idx;
            if (idx >= 0)
            {
                if (idx < bar.Value) bar.Value = idx;
                else if (idx >= bar.Value + VisibleRows) bar.Value = idx - VisibleRows + 1;
            }
            Invalidate();
            if (SelectionChanged != null) SelectionChanged(this, EventArgs.Empty);
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            bar.SetRange(Items.Count, VisibleRows);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            g.Clear(Color.Black);
            int w = Width - bar.Width;
            g.DrawString(Header, Font, Brushes.White, 4, 3);
            if (!string.IsNullOrEmpty(HeaderRight)) g.DrawString(HeaderRight, Font, Brushes.White, RightColumn, 3);
            int y = RowHeight + 2;
            for (int i = bar.Value; i < Items.Count && y < Height; i++, y += RowHeight)
            {
                var it = Items[i];
                bool sel = i == SelectedIndex;
                if (sel) using (var b = new SolidBrush(DdoTheme.WorldSelected)) g.FillRectangle(b, 0, y, w, RowHeight);
                var f = sel ? DdoTheme.UiBold : Font;
                using (var sf = new StringFormat { Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap })
                {
                    g.DrawString(it.Text, f, Brushes.White, new RectangleF(4, y + 2, RightColumn - 8, RowHeight), sf);
                    if (!string.IsNullOrEmpty(it.Right))
                        using (var b = new SolidBrush(it.RightColor))
                            g.DrawString(it.Right, f, b, new RectangleF(RightColumn, y + 2, w - RightColumn, RowHeight), sf);
                }
            }
        }

        private int RowAt(int y)
        {
            if (y < RowHeight + 2) return -1;
            int idx = bar.Value + (y - RowHeight - 2) / RowHeight;
            return idx < Items.Count ? idx : -1;
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            Focus();
            int idx = RowAt(e.Y);
            if (idx >= 0) Select(idx);
        }

        protected override void OnMouseDoubleClick(MouseEventArgs e)
        {
            base.OnMouseDoubleClick(e);
            if (RowAt(e.Y) >= 0 && ItemActivated != null) ItemActivated(this, EventArgs.Empty);
        }

        protected override void OnMouseWheel(MouseEventArgs e)
        {
            bar.Value -= Math.Sign(e.Delta);
        }

        protected override bool IsInputKey(Keys keyData)
        {
            return keyData == Keys.Up || keyData == Keys.Down || base.IsInputKey(keyData);
        }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            base.OnKeyDown(e);
            if (e.KeyCode == Keys.Up) Select(Math.Max(0, SelectedIndex - 1));
            else if (e.KeyCode == Keys.Down) Select(SelectedIndex + 1);
            else if (e.KeyCode == Keys.Enter && ItemActivated != null) ItemActivated(this, EventArgs.Empty);
        }
    }

    /// <summary>Shared launcher art: theme images, and buttons whose label is drawn on the theme's blank button.</summary>
    internal sealed class DdoArt
    {
        public readonly string DdoDir;
        public readonly string ThemeDir;

        public DdoArt(string ddoDir)
        {
            DdoDir = ddoDir ?? "";
            ThemeDir = string.IsNullOrEmpty(ddoDir) ? "" : Path.Combine(ddoDir, @"themes\DDO");
        }

        public Image Load(string fileName)
        {
            if (string.IsNullOrEmpty(ThemeDir)) return null;
            string p = Path.Combine(ThemeDir, fileName);
            if (!File.Exists(p)) return null;
            try { return Image.FromStream(new MemoryStream(File.ReadAllBytes(p))); } catch { return null; }
        }

        private Image Fallback(int w, int h, string text, bool red)
        {
            var fb = new Bitmap(w, h);
            using (var g = Graphics.FromImage(fb))
            {
                var r = new Rectangle(0, 0, w, h);
                Color c1 = red ? Color.FromArgb(204, 52, 18) : Color.FromArgb(42, 34, 38);
                Color c2 = red ? Color.FromArgb(118, 14, 10) : Color.FromArgb(18, 16, 22);
                using (var br = new LinearGradientBrush(r, c1, c2, 90f)) g.FillRectangle(br, r);
                using (var pen = new Pen(Color.FromArgb(196, 154, 72), 1f)) g.DrawRectangle(pen, 0, 0, w - 1, h - 1);
                if (!string.IsNullOrEmpty(text))
                    using (var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
                    using (var f = new Font("Georgia", 9f, FontStyle.Bold))
                        g.DrawString(text, f, Brushes.White, new RectangleF(0, 0, w, h), sf);
            }
            return fb;
        }

        /// <summary>Normal/over/pressed images: the theme's own (e.g. btn_account_*) or Button_* with `text` drawn on.</summary>
        public Image[] ButtonImages(string prefix, string text, int w, int h, bool red = true)
        {
            Image n = null, o = null, d = null;
            if (!string.IsNullOrEmpty(prefix))
            {
                n = Load(prefix + "_normal.png");
                o = Load(prefix + "_over.png");
                d = Load(prefix + "_pressed.png");
            }
            if (n != null) return new[] { n, o ?? n, d ?? n };
            if (text == null) return new[] { Fallback(w, h, "", red), Fallback(w, h, "", red), Fallback(w, h, "", red) };
            Image bn = Load("Button_Normal.png"), bo = Load("Button_Over.png"), bd = Load("Button_Pressed.png");
            if (bn == null) { var f = Fallback(w, h, text, red); return new[] { f, f, f }; }
            return new[] { Label(bn, text, w, h, Color.White), Label(bo ?? bn, text, w, h, Color.White), Label(bd ?? bn, text, w, h, Color.Yellow) };
        }

        private Image Label(Image blank, string text, int w, int h, Color color)
        {
            var bmp = new Bitmap(w, h);
            using (var g = Graphics.FromImage(bmp))
            using (var font = DdoTheme.ButtonFont(DdoDir, 11f))
            using (var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
            {
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
                g.DrawImage(blank, 0, 0, w, h);
                var r = new RectangleF(0, 1, w, h);
                using (var sh = new SolidBrush(Color.FromArgb(200, 0, 0, 0))) g.DrawString(text, font, sh, new RectangleF(1, 2, w, h), sf);
                using (var b = new SolidBrush(color)) g.DrawString(text, font, b, r, sf);
            }
            return bmp;
        }

        public PictureBox Button(int x, int y, int w, int h, Image[] imgs)
        {
            var pb = new PictureBox
            {
                Location = new Point(x, y),
                Size = new Size(w, h),
                BackColor = Color.Transparent,
                Cursor = Cursors.Hand,
                SizeMode = PictureBoxSizeMode.StretchImage
            };
            SetImages(pb, imgs);
            pb.MouseEnter += (s, e) => { var i = (Image[])pb.Tag; if (pb.Enabled) pb.Image = i[1]; };
            pb.MouseLeave += (s, e) => { pb.Image = ((Image[])pb.Tag)[0]; };
            pb.MouseDown  += (s, e) => { pb.Image = ((Image[])pb.Tag)[2]; };
            pb.MouseUp    += (s, e) => { pb.Image = ((Image[])pb.Tag)[1]; };
            return pb;
        }

        public static void SetImages(PictureBox pb, Image[] imgs)
        {
            pb.Tag = imgs;
            pb.Image = imgs[0];
        }
    }

    /// <summary>A popup in the launcher's style: CTL_BG frame (like the Options dialog) and the theme title bar.</summary>
    internal class DdoDialog : Form
    {
        protected readonly DdoArt Art;
        private readonly Image frame, titleBar;
        private readonly string title;
        protected readonly Rectangle Body;

        public DdoDialog(DdoArt art, string title, int w, int h)
        {
            Art = art;
            this.title = title;
            frame = art.Load("CTL_BG.png");
            titleBar = art.Load("Popup_TitleBar.png");
            DoubleBuffered = true;
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterParent;
            ShowInTaskbar = false;
            Size = new Size(w, h);
            BackColor = Color.Black;
            ForeColor = Color.White;
            Font = DdoTheme.Ui;
            Text = title;
            Body = new Rectangle(30, 42, w - 60, h - 72);
            var close = art.Button(w - 46, 12, 20, 21, art.ButtonImages("Quit", null, 20, 21, false));
            close.Click += (s, e) => Close();
            Controls.Add(close);
            MouseDown += (s, e) =>
            {
                if (e.Button == MouseButtons.Left && e.Y < 40) { NativeWin.ReleaseCapture(); NativeWin.SendMessage(Handle, 0xA1, 0x2, 0); }
            };
            KeyPreview = true;
            KeyDown += (s, e) => { if (e.KeyCode == Keys.Escape) Close(); };
        }

        protected override void OnPaintBackground(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.Clear(Color.Black);
            if (frame != null)
            {
                // 9-slice like DDO.qss ".ShardTransfer { border-image: CTL_BG.png 32 82 38 85 fill stretch }"
                int l = 85, t = 32, r = 82, b = 38;
                int sw = frame.Width, sh = frame.Height, W = Width, H = Height;
                int dl = Math.Min(l, W / 3), dr = Math.Min(r, W / 3);
                Action<Rectangle, Rectangle> d = (dst, src) => g.DrawImage(frame, dst, src, GraphicsUnit.Pixel);
                g.InterpolationMode = InterpolationMode.HighQualityBilinear;
                g.PixelOffsetMode = PixelOffsetMode.Half;
                d(new Rectangle(0, 0, dl, t), new Rectangle(0, 0, l, t));
                d(new Rectangle(dl, 0, W - dl - dr, t), new Rectangle(l, 0, sw - l - r, t));
                d(new Rectangle(W - dr, 0, dr, t), new Rectangle(sw - r, 0, r, t));
                d(new Rectangle(0, t, dl, H - t - b), new Rectangle(0, t, l, sh - t - b));
                d(new Rectangle(dl, t, W - dl - dr, H - t - b), new Rectangle(l, t, sw - l - r, sh - t - b));
                d(new Rectangle(W - dr, t, dr, H - t - b), new Rectangle(sw - r, t, r, sh - t - b));
                d(new Rectangle(0, H - b, dl, b), new Rectangle(0, sh - b, l, b));
                d(new Rectangle(dl, H - b, W - dl - dr, b), new Rectangle(l, sh - b, sw - l - r, b));
                d(new Rectangle(W - dr, H - b, dr, b), new Rectangle(sw - r, sh - b, r, b));
            }
            else
            {
                using (var p = new Pen(Color.FromArgb(150, 96, 48), 2f)) g.DrawRectangle(p, 1, 1, Width - 3, Height - 3);
            }
            var tb = new Rectangle(14, 12, Width - 66, 22);
            if (titleBar != null) g.DrawImage(titleBar, tb);
            using (var f = new Font("Georgia", 10f, FontStyle.Bold))
            using (var br = new SolidBrush(DdoTheme.Gold))
                g.DrawString(title, f, br, tb.X + 8, tb.Y + 3);
        }

        protected Label AddLabel(string text, int x, int y, int w, int h, Font f = null, Color? color = null)
        {
            var l = new Label
            {
                Text = text, Location = new Point(x, y), Size = new Size(w, h), BackColor = Color.Transparent,
                ForeColor = color ?? Color.White, Font = f ?? DdoTheme.Ui
            };
            Controls.Add(l);
            return l;
        }

        protected PictureBox AddButton(string text, int x, int y, EventHandler click)
        {
            var b = Art.Button(x, y, 109, 30, Art.ButtonImages(null, text, 109, 30));
            b.Click += click;
            Controls.Add(b);
            return b;
        }
    }

    /// <summary>Asks for one line of text (an account name) in the launcher's style.</summary>
    internal sealed class DdoInputDialog : DdoDialog
    {
        public string Value { get { return box.Text.Trim(); } }
        private readonly TextBox box;

        public DdoInputDialog(DdoArt art, string title, string prompt, string initial) : base(art, title, 380, 190)
        {
            AddLabel(prompt, 34, 48, 312, 34);
            box = new TextBox
            {
                Text = initial ?? "", MaxLength = 20, Location = new Point(34, 86), Size = new Size(312, 22),
                BackColor = Color.Black, ForeColor = Color.White, BorderStyle = BorderStyle.FixedSingle, Font = DdoTheme.Ui
            };
            Controls.Add(box);
            AddButton("OK", 120, 122, (s, e) => { DialogResult = DialogResult.OK; Close(); });
            AddButton("CANCEL", 237, 122, (s, e) => { DialogResult = DialogResult.Cancel; Close(); });
            box.KeyDown += (s, e) => { if (e.KeyCode == Keys.Enter) { DialogResult = DialogResult.OK; Close(); } };
        }
    }

    internal static class MiniJson
    {
        public static string Str(string json, string key)
        {
            var m = Regex.Match(json ?? "", "\"" + Regex.Escape(key) + "\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");
            if (!m.Success) return "";
            return Regex.Unescape(m.Groups[1].Value);
        }

        public static bool Bool(string json, string key)
        {
            return Regex.IsMatch(json ?? "", "\"" + Regex.Escape(key) + "\"\\s*:\\s*true");
        }

        /// <summary>The objects of a flat array `"key": [ {...}, {...} ]`.</summary>
        public static List<string> Objects(string json, string key)
        {
            var list = new List<string>();
            var m = Regex.Match(json ?? "", "\"" + Regex.Escape(key) + "\"\\s*:\\s*\\[(.*?)\\]", RegexOptions.Singleline);
            if (!m.Success) return list;
            foreach (Match o in Regex.Matches(m.Groups[1].Value, "\\{[^{}]*\\}")) list.Add(o.Value);
            return list;
        }
    }

    /// <summary>ACCOUNT: the Co-Op account name and the Discord account this install is linked to.</summary>
    internal sealed class AccountDialog : DdoDialog
    {
        private readonly Func<string, int, string> run;
        private readonly Action<string> openUrl;
        private readonly Label lblAccount, lblDiscord, lblStatus;
        private readonly PictureBox btnLink, btnChange;
        private readonly string localAccount;
        private bool linked;
        private bool busy;

        public AccountDialog(DdoArt art, Func<string, int, string> run, Action<string> openUrl, string localAccount)
            : base(art, "Account", 460, 300)
        {
            this.run = run;
            this.openUrl = openUrl;
            this.localAccount = localAccount;
            AddLabel("Account name:", 34, 52, 110, 18, DdoTheme.UiBold);
            lblAccount = AddLabel(localAccount, 150, 52, 270, 18, DdoTheme.UiBold, DdoTheme.Gold);
            AddLabel("Other players add you to their Co-Op sessions by this name.", 34, 72, 390, 18, null, Color.Silver);
            AddLabel("Discord:", 34, 104, 110, 18, DdoTheme.UiBold);
            lblDiscord = AddLabel("Checking...", 150, 104, 270, 18);
            AddLabel("Linking connects this launcher to your Discord account on the DDO Offline server.", 34, 124, 390, 30, null, Color.Silver);
            lblStatus = AddLabel("", 34, 160, 390, 34, null, Color.FromArgb(0x9e, 0x9f, 0x28));
            btnChange = AddButton("RENAME", 104, 210, (s, e) => Rename());
            btnLink = AddButton("LINK", 225, 210, (s, e) => LinkOrUnlink());
            Shown += async (s, e) => await RefreshAsync(true);
        }

        private async Task RefreshAsync(bool claimIfMissing)
        {
            string json = await Task.Run(() => run("account status", 20000));
            string err = MiniJson.Str(json, "error");
            if (!string.IsNullOrEmpty(err))
            {
                lblDiscord.Text = "Not available";
                lblStatus.Text = err;
                return;
            }
            string acct = MiniJson.Str(json, "account");
            if (string.IsNullOrEmpty(acct) && claimIfMissing && !string.IsNullOrEmpty(localAccount))
            {
                lblStatus.Text = "Registering your account name...";
                string c = await Task.Run(() => run("account claim " + localAccount, 20000));
                string cerr = MiniJson.Str(c, "error");
                if (!string.IsNullOrEmpty(cerr)) { lblStatus.Text = cerr + " Use RENAME to pick another."; }
                else { await RefreshAsync(false); return; }
            }
            lblAccount.Text = string.IsNullOrEmpty(acct) ? localAccount + " (not registered)" : acct;
            string user = MiniJson.Str(json, "username");
            linked = Regex.IsMatch(json, "\"discord\"\\s*:\\s*\\{");
            lblDiscord.Text = linked ? "Linked as " + user : "Not linked";
            lblDiscord.ForeColor = linked ? DdoTheme.StatusUp : Color.White;
            DdoArt.SetImages(btnLink, Art.ButtonImages(null, linked ? "UNLINK" : "LINK", 109, 30));
            if (lblStatus.Text.StartsWith("Registering") || lblStatus.Text.StartsWith("Waiting")) lblStatus.Text = "";
        }

        private async void LinkOrUnlink()
        {
            if (busy) return;
            busy = true;
            try
            {
                if (linked)
                {
                    await Task.Run(() => run("account unlink", 20000));
                    await RefreshAsync(false);
                    return;
                }
                string json = await Task.Run(() => run("account link", 20000));
                string url = MiniJson.Str(json, "url");
                if (string.IsNullOrEmpty(url)) { lblStatus.Text = MiniJson.Str(json, "error"); return; }
                openUrl(url);
                lblStatus.Text = "Waiting for Discord... finish signing in in your browser.";
                for (int i = 0; i < 60 && !IsDisposed; i++)
                {
                    await Task.Delay(3000);
                    if (IsDisposed) return;
                    await RefreshAsync(false);
                    if (linked) { lblStatus.Text = "Discord account linked!"; return; }
                }
                if (!IsDisposed) lblStatus.Text = "Discord sign-in didn't finish. Press LINK to try again.";
            }
            finally { busy = false; }
        }

        private async void Rename()
        {
            using (var d = new DdoInputDialog(Art, "Account name", "New account name (3-20 letters, numbers, _ or -):", lblAccount.Text.Split(' ')[0]))
            {
                if (d.ShowDialog(this) != DialogResult.OK || string.IsNullOrEmpty(d.Value)) return;
                if (!Regex.IsMatch(d.Value, "^[A-Za-z][A-Za-z0-9_-]{2,19}$")) { lblStatus.Text = "Account names are 3-20 letters, numbers, _ or -, starting with a letter."; return; }
                string res = await Task.Run(() => run("account claim " + d.Value, 20000));
                string err = MiniJson.Str(res, "error");
                lblStatus.Text = string.IsNullOrEmpty(err) ? "Account name changed." : err;
                if (string.IsNullOrEmpty(err)) await RefreshAsync(false);
            }
        }
    }

    /// <summary>CO-OP > My players: who may join this player's session.</summary>
    internal sealed class CoopPlayersDialog : DdoDialog
    {
        private readonly Func<string, int, string> run;
        private readonly DdoList list = new DdoList();
        private readonly Label lblStatus;

        public CoopPlayersDialog(DdoArt art, Func<string, int, string> run) : base(art, "Co-Op players", 420, 360)
        {
            this.run = run;
            AddLabel("Players who can join your session when you host:", 34, 48, 350, 18);
            list.Location = new Point(34, 70);
            list.Size = new Size(350, 160);
            list.Header = "Player:";
            list.HeaderRight = "Status:";
            list.RightColumn = 220;
            Controls.Add(list);
            lblStatus = AddLabel("", 34, 236, 350, 30, null, Color.FromArgb(0x9e, 0x9f, 0x28));
            AddButton("ADD", 34, 274, async (s, e) => await AddAsync());
            AddButton("REMOVE", 154, 274, async (s, e) => await RemoveAsync());
            Shown += async (s, e) => await LoadAsync();
        }

        private async Task LoadAsync()
        {
            string json = await Task.Run(() => run("coop list", 20000));
            string err = MiniJson.Str(json, "error");
            list.Items.Clear();
            foreach (string o in MiniJson.Objects(json, "added"))
            {
                bool on = MiniJson.Bool(o, "online");
                list.Items.Add(new DdoListItem { Text = MiniJson.Str(o, "account"), Right = on ? "Hosting" : "Offline", RightColor = on ? DdoTheme.StatusUp : DdoTheme.StatusDown });
            }
            list.RefreshItems();
            lblStatus.Text = !string.IsNullOrEmpty(err) ? err : (list.Items.Count == 0 ? "No one yet. Press ADD and enter a player's account name." : "");
        }

        private async Task AddAsync()
        {
            using (var d = new DdoInputDialog(Art, "Add player", "Account name of the player to add:", ""))
            {
                if (d.ShowDialog(this) != DialogResult.OK || string.IsNullOrEmpty(d.Value)) return;
                if (!Regex.IsMatch(d.Value, "^[A-Za-z][A-Za-z0-9_-]{2,19}$")) { lblStatus.Text = "That isn't a valid account name."; return; }
                string res = await Task.Run(() => run("coop add " + d.Value, 20000));
                string err = MiniJson.Str(res, "error");
                await LoadAsync();
                lblStatus.Text = string.IsNullOrEmpty(err) ? MiniJson.Str(res, "account") + " can now join your session." : err;
            }
        }

        private async Task RemoveAsync()
        {
            var it = list.Selected;
            if (it == null) { lblStatus.Text = "Select a player first."; return; }
            await Task.Run(() => run("coop remove " + it.Text, 20000));
            await LoadAsync();
        }
    }

    internal sealed class SplashForm : Form
    {
        private readonly Image splashImg;
        public string StatusText = "Initializing DDO Offline ...";

        public SplashForm(string ddoDir)
        {
            DoubleBuffered = true;
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            Size = new Size(704, 539);
            BackColor = Color.Black;
            TopMost = true;
            ShowInTaskbar = false;

            if (!string.IsNullOrEmpty(ddoDir))
            {
                // The official launcher's own splash art (same image as the real DDO launcher).
                string official = Path.Combine(ddoDir, @"en\splash_screen_en.bmp");
                if (File.Exists(official))
                {
                    try
                    {
                        var bmp = new Bitmap(Image.FromStream(new MemoryStream(File.ReadAllBytes(official))));
                        if (bmp.Width == 704 && bmp.Height == 539)
                        {
                            // Gold "ONLINE" under the logo -> "OFFLINE" (stone texture sampled left of the word).
                            Wordmark.Patch(bmp, new Rectangle(211, 145, 126, 23), new Rectangle(186, 145, 20, 23), 7,
                                           Color.FromArgb(252, 226, 120), Color.FromArgb(232, 172, 62), Color.FromArgb(196, 132, 58),
                                           Color.FromArgb(40, 16, 4));
                        }
                        Size = bmp.Size;
                        splashImg = bmp;
                    }
                    catch { }
                }
            }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            if (splashImg != null)
            {
                g.DrawImage(splashImg, 0, 0, Width, Height);
            }
            else
            {
                using (var br = new LinearGradientBrush(new Rectangle(0, 0, Width, Height), Color.FromArgb(32, 14, 18), Color.FromArgb(8, 8, 12), 90f))
                    g.FillRectangle(br, 0, 0, Width, Height);
                using (var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
                using (var fB = new Font("Georgia", 22f, FontStyle.Bold))
                using (var brG = new SolidBrush(Color.FromArgb(238, 198, 92)))
                    g.DrawString("DUNGEONS & DRAGONS OFFLINE", fB, brG, new RectangleF(0, 0, Width, Height), sf);
            }
            // Small yellow status line in the top-left corner, like the official launcher.
            using (var fStat = new Font("Tahoma", 8.25f, FontStyle.Regular))
            using (var brYel = new SolidBrush(Color.FromArgb(255, 255, 0)))
                g.DrawString(StatusText, fStat, brYel, 3, 3);
            using (var pen = new Pen(Color.FromArgb(70, 70, 70), 1f))
                g.DrawRectangle(pen, 0, 0, Width - 1, Height - 1);
        }
    }

    internal sealed class LauncherForm : Form
    {
        private const string Repo = "ajtchess-code/ddo-offline";
        private const string DiscordInvite = "https://discord.gg/ddo-offline";
        private const string DiscordSupport = "https://discord.com/channels/1577710697092092164/1578105367806615634";

        private readonly string appRoot;
        private readonly string pyExe;
        private readonly string ddoDir;
        private readonly string themeDir;
        private readonly string communityUrl;
        private readonly string supportUrl;
        private string accountName = "";
        private bool coopHostEnabled;
        private DdoArt art;
        private readonly string bindHost;
        private readonly int glsPort;

        private readonly Font fWorldBig = new Font("Segoe UI", 16f, FontStyle.Bold);
        private readonly Font fBold     = new Font("Segoe UI", 9f, FontStyle.Bold);
        private readonly Font fReg      = new Font("Segoe UI", 9f, FontStyle.Regular);
        // Official news styles (newsfeed.css): Arial, 9pt bold yellow titles, 8pt italic dates, 8pt body.
        private readonly Font fItalic   = new Font("Arial", 8f, FontStyle.Italic);
        private readonly Font fNewsTtl  = new Font("Arial", 9f, FontStyle.Bold);
        private readonly Font fNewsBody = new Font("Arial", 8f, FontStyle.Regular);
        private readonly Font fTahoma   = new Font("Tahoma", 8.25f, FontStyle.Regular);

        private static GraphicsPath RoundedRect(RectangleF r, float radius)
        {
            float d = radius * 2f;
            var p = new GraphicsPath();
            p.AddArc(r.X, r.Y, d, d, 180, 90);
            p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }

        private Panel pnlPatch, pnlWorld;
        private PictureBox patchCanvas;
        private Label lblWorldTitle, lblUp, lblLast;
        private DdoList lstWorlds;
        private RichTextBox rtNews;
        private DdoScrollBar newsBar;
        private PictureBox btnCoop;
        private Panel pnlCoopLinks;
        private LinkLabel lnkHosting;
        private bool coopMode;
        private Timer coopRefresh;

        private readonly List<PatchRow> patchRows = new List<PatchRow>
        {
            new PatchRow { Task = "Overall",  Status = "Checking GitHub...", Pct = 10, Done = false, Active = false },
            new PatchRow { Task = "Check",    Status = "Querying main...",   Pct = 25, Done = false, Active = true  },
            new PatchRow { Task = "Download", Status = "Waiting...",         Pct = 0,  Done = false, Active = false },
            new PatchRow { Task = "Files",    Status = "Waiting...",         Pct = 0,  Done = false, Active = false }
        };
        private string patchDetailText = "Checking github.com/" + Repo + " for updates...";
        private int patchMainPct = 10;

        private readonly List<WorldItem> worlds = new List<WorldItem>
        {
            new WorldItem { Display = "DDO Offline",           LastPlayed = "Today", Slug = "the_grotto" },
            new WorldItem { Display = "DDO Offline [Harbor]",  LastPlayed = "",      Slug = "the_harbor" },
            new WorldItem { Display = "DDO Offline [Market]",  LastPlayed = "",      Slug = "the_marketplace" },
            new WorldItem { Display = "DDO Offline [Korthos]", LastPlayed = "",      Slug = "korthos_village" },
            new WorldItem { Display = "DDO Offline [Heroes]",  LastPlayed = "",      Slug = "hall_of_heroes_eberron" }
        };

        // Developer preview (`--preview patch|world`): hold one screen with sample data, no Python/network.
        internal string PreviewMode = "";

        public LauncherForm(string rootDir)
        {
            ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072; // TLS 1.2
            appRoot = rootDir;
            ddoDir = "";
            communityUrl = DiscordInvite;
            supportUrl = DiscordSupport;
            bindHost = "127.0.0.1";
            glsPort = 8080;

            LoadConfig(ref ddoDir, ref communityUrl, ref supportUrl, ref bindHost, ref glsPort);
            themeDir = !string.IsNullOrEmpty(ddoDir) ? Path.Combine(ddoDir, @"themes\DDO") : "";
            art = new DdoArt(ddoDir);
            pyExe = ResolvePythonExe(appRoot);

            DoubleBuffered = true;
            Text = "Dungeons & Dragons Offline Launcher";
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            Size = new Size(771, 573);
            BackColor = Color.FromArgb(10, 8, 10);
            ForeColor = Color.White;

            TryLoadIcon();
            BackgroundImage = BuildBackgroundBitmap();

            MouseDown += (s, e) =>
            {
                if (e.Button == MouseButtons.Left && e.Y <= 82)
                {
                    NativeWin.ReleaseCapture();
                    NativeWin.SendMessage(Handle, 0xA1, 0x2, 0);
                }
            };

            BuildTopBar();
            BuildPatchPanel();
            BuildWorldPanel();
            BuildNewsPanel();

            Shown += async (s, e) =>
            {
                Activate();
                if (PreviewMode == "patch")
                {
                    patchRows[0].Status = "Downloading update"; patchRows[0].Pct = 33;
                    patchRows[1].Status = "Commit 1a2b3c4"; patchRows[1].Pct = 100; patchRows[1].Done = true; patchRows[1].Active = false;
                    patchRows[2].Status = "Fetching GitHub zip..."; patchRows[2].Pct = 50; patchRows[2].Active = true;
                    patchDetailText = "Downloading the latest DDO Offline update ...";
                    patchMainPct = 33;
                    AppendNews("DDO Offline — Preview", DateTime.Now.ToString("ddd, dd MMM yyyy"), "Sample news text for the launcher preview.");
                    RedrawPatch();
                    return;
                }
                if (PreviewMode == "world")
                {
                    pnlPatch.Visible = false;
                    pnlWorld.Visible = true;
                    AppendNews("DDO Offline — Preview", DateTime.Now.ToString("ddd, dd MMM yyyy"), "Sample news text for the launcher preview.");
                    return;
                }
                await Task.WhenAll(LoadGitHubNewsAsync(), RunPatchCheckAsync(false));
            };
        }

        public string DdoInstallDir { get { return ddoDir; } }

        private static string ExtractJsonString(string json, string key)
        {
            var m = Regex.Match(json, "\"" + Regex.Escape(key) + "\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");
            if (!m.Success) return "";
            return m.Groups[1].Value.Replace("\\\\", "\\").Replace("\\\"", "\"");
        }

        private static int ExtractJsonInt(string json, string key, int fallback)
        {
            var m = Regex.Match(json, "\"" + Regex.Escape(key) + "\"\\s*:\\s*(\\d+)");
            int v;
            return (m.Success && int.TryParse(m.Groups[1].Value, out v)) ? v : fallback;
        }

        private void LoadConfig(ref string ddo, ref string comm, ref string supp, ref string host, ref int port)
        {
            string cfgPath = Path.Combine(appRoot, "config.json");
            if (File.Exists(cfgPath))
            {
                try
                {
                    string raw = File.ReadAllText(cfgPath, Encoding.UTF8);
                    string v;
                    v = ExtractJsonString(raw, "ddo_install_dir"); if (!string.IsNullOrEmpty(v)) ddo = v;
                    v = ExtractJsonString(raw, "community_url");   if (!string.IsNullOrEmpty(v)) comm = v;
                    v = ExtractJsonString(raw, "support_url");     if (!string.IsNullOrEmpty(v)) supp = v;
                    v = ExtractJsonString(raw, "bind_host");       if (!string.IsNullOrEmpty(v)) host = v;
                    port = ExtractJsonInt(raw, "gls_http_port", port);
                    accountName = ExtractJsonString(raw, "account_name");
                    coopHostEnabled = Regex.IsMatch(raw, "\"coop_host_enabled\"\\s*:\\s*true");
                    // Installs from before the Discord server still point these at GitHub.
                    if (comm == "https://github.com/" + Repo) comm = DiscordInvite;
                    if (supp == "https://github.com/" + Repo + "/issues") supp = DiscordSupport;
                }
                catch { }
            }
            if (string.IsNullOrEmpty(ddo))
            {
                foreach (string c in new[] {
                    @"C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online",
                    @"C:\Program Files\StandingStoneGames\Dungeons & Dragons Online",
                    @"C:\Program Files (x86)\Steam\steamapps\common\Dungeons & Dragons Online",
                    @"C:\Games\Dungeons & Dragons Online"
                })
                {
                    if (File.Exists(Path.Combine(c, @"themes\DDO\Mainform_background.png")) ||
                        File.Exists(Path.Combine(c, @"x64\dndclient64.exe")))
                    {
                        ddo = c;
                        break;
                    }
                }
            }
        }

        private static string ResolvePythonExe(string root)
        {
            string embed = Path.Combine(root, @"runtime\python.exe");
            if (File.Exists(embed)) return embed;
            string metaPath = Path.Combine(root, @"data\install_meta.json");
            if (File.Exists(metaPath))
            {
                try
                {
                    string pe = ExtractJsonString(File.ReadAllText(metaPath, Encoding.UTF8), "python_exe");
                    if (!string.IsNullOrEmpty(pe) && File.Exists(pe)) return pe;
                }
                catch { }
            }
            string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string dir in pathEnv.Split(';'))
            {
                if (string.IsNullOrWhiteSpace(dir)) continue;
                if (dir.IndexOf("windowsapps", StringComparison.OrdinalIgnoreCase) >= 0) continue;
                foreach (string nm in new[] { "python.exe", "python3.exe" })
                {
                    string cand = Path.Combine(dir.Trim(), nm);
                    if (File.Exists(cand)) return cand;
                }
            }
            return "python.exe";
        }

        private void TryLoadIcon()
        {
            var cands = new List<string>();
            if (!string.IsNullOrEmpty(ddoDir)) cands.Add(Path.Combine(ddoDir, "dndlauncher.exe"));
            cands.Add(Path.Combine(appRoot, @"installer\ddo_offline.ico"));
            foreach (string p in cands)
            {
                if (File.Exists(p))
                {
                    try { Icon = Icon.ExtractAssociatedIcon(p); return; } catch { }
                }
            }
        }

        private Image LoadThemeBitmap(string fileName)
        {
            if (string.IsNullOrEmpty(themeDir)) return null;
            string p = Path.Combine(themeDir, fileName);
            if (!File.Exists(p)) return null;
            try { return Image.FromStream(new MemoryStream(File.ReadAllBytes(p))); } catch { return null; }
        }

        private Bitmap BuildBackgroundBitmap()
        {
            var bmp = new Bitmap(771, 573);
            using (var g = Graphics.FromImage(bmp))
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
                Image raw = LoadThemeBitmap("Mainform_background.png");
                if (raw != null)
                {
                    var art = new Bitmap(771, 573);
                    using (var ga = Graphics.FromImage(art)) ga.DrawImage(raw, 0, 0, 771, 573);
                    // Silver "ONLINE" under the logo -> "OFFLINE" (leather sampled just left of the word).
                    Wordmark.Patch(art, new Rectangle(84, 82, 91, 19), new Rectangle(72, 82, 11, 19), 5,
                                   Color.FromArgb(252, 252, 252), Color.FromArgb(178, 178, 182), Color.FromArgb(236, 236, 238),
                                   Color.FromArgb(12, 12, 14));
                    g.DrawImage(art, 0, 0, 771, 573);
                    art.Dispose();
                    raw.Dispose();
                }
                else
                {
                    g.Clear(Color.FromArgb(14, 12, 16));
                    using (var pen = new Pen(Color.FromArgb(150, 96, 48), 2f))
                    {
                        g.DrawRectangle(pen, 0, 0, 770, 572);
                        g.DrawLine(pen, 406, 82, 406, 560);
                        g.DrawLine(pen, 418, 336, 730, 336);
                    }
                    using (var f = new Font("Georgia", 15f, FontStyle.Bold))
                    using (var br = new SolidBrush(Color.FromArgb(225, 178, 72)))
                        g.DrawString("DDO OFFLINE", f, br, 24, 28);
                }
            }
            return bmp;
        }

        private PictureBox MakeImageButton(int x, int y, int w, int h, string normF, string overF, string downF, string fallbackText, bool isRed = true)
        {
            Image imgNorm = LoadThemeBitmap(normF);
            Image imgOver = LoadThemeBitmap(overF) ?? imgNorm;
            Image imgDown = LoadThemeBitmap(downF) ?? imgNorm;

            var pb = new PictureBox
            {
                Location = new Point(x, y),
                Size = new Size(w, h),
                BackColor = Color.Transparent,
                Cursor = Cursors.Hand,
                SizeMode = PictureBoxSizeMode.StretchImage
            };
            if (imgNorm != null)
            {
                pb.Image = imgNorm;
                pb.MouseEnter += (s, e) => pb.Image = imgOver;
                pb.MouseLeave += (s, e) => pb.Image = imgNorm;
                pb.MouseDown  += (s, e) => pb.Image = imgDown;
                pb.MouseUp    += (s, e) => pb.Image = imgOver;
            }
            else
            {
                var fb = new Bitmap(w, h);
                using (var g = Graphics.FromImage(fb))
                {
                    var r = new Rectangle(0, 0, w, h);
                    Color c1 = isRed ? Color.FromArgb(204, 52, 18) : Color.FromArgb(42, 34, 38);
                    Color c2 = isRed ? Color.FromArgb(118, 14, 10) : Color.FromArgb(18, 16, 22);
                    using (var br = new LinearGradientBrush(r, c1, c2, 90f)) g.FillRectangle(br, r);
                    using (var pen = new Pen(Color.FromArgb(196, 154, 72), 1f)) g.DrawRectangle(pen, 0, 0, w - 1, h - 1);
                    if (!string.IsNullOrEmpty(fallbackText))
                    {
                        using (var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
                        using (var f = new Font("Georgia", 9f, FontStyle.Bold))
                            g.DrawString(fallbackText, f, Brushes.White, new RectangleF(0, 0, w, h), sf);
                    }
                }
                pb.Image = fb;
            }
            return pb;
        }

        private void BuildTopBar()
        {
            // Same buttons and spots as the official launcher (measured from it): COMMUNITY, ACCOUNT, SUPPORT.
            var btnComm = art.Button(258, 45, 109, 30, art.ButtonImages("btn_community", "COMMUNITY", 109, 30));
            var btnAcct = art.Button(369, 45, 109, 30, art.ButtonImages("btn_account", "ACCOUNT", 109, 30));
            var btnSupp = art.Button(478, 45, 109, 30, art.ButtonImages("btn_support", "SUPPORT", 109, 30));
            btnComm.Click += (s, e) => OpenUrl(communityUrl);
            btnSupp.Click += (s, e) => OpenUrl(supportUrl);
            btnAcct.Click += (s, e) =>
            {
                using (var d = new AccountDialog(art, RunDdo, OpenUrl, accountName)) d.ShowDialog(this);
                ReloadAccountName();
            };
            var tips = new ToolTip();
            tips.SetToolTip(btnComm, "Join the DDO Offline Discord server");
            tips.SetToolTip(btnAcct, "Your account name and Discord link");
            tips.SetToolTip(btnSupp, "Get help in the Discord support channel");

            var btnLang = art.Button(636, 50, 20, 21, art.ButtonImages("lang_en", "EN", 20, 21, false));
            var btnMenu = art.Button(666, 50, 20, 21, art.ButtonImages("Menu_Up", "v", 20, 21, false));
            var btnMin  = art.Button(696, 50, 20, 21, art.ButtonImages("Minimize", "-", 20, 21, false));
            var btnQuit = art.Button(726, 50, 20, 21, art.ButtonImages("Quit", "X", 20, 21, false));
            tips.SetToolTip(btnMenu, "Access the Launcher Menu");
            tips.SetToolTip(btnMin, "Minimize the Main Launcher Window");
            tips.SetToolTip(btnQuit, "Exit the Launcher");

            btnMin.Click  += (s, e) => WindowState = FormWindowState.Minimized;
            btnQuit.Click += (s, e) => Close();

            // The official launcher menu style (QMenu in DDO.qss).
            var ctx = DdoMenuRenderer.MakeMenu();
            ctx.Items.Add("Web Dashboard...", null, (s, e) => OpenUrl("http://" + bindHost + ":" + glsPort + "/ui"));
            ctx.Items.Add("Offline DDO Store...", null, (s, e) => OpenUrl("http://" + bindHost + ":" + glsPort + "/store/"));
            var hostItem = new ToolStripMenuItem("Host Co-Op When I Play") { Checked = coopHostEnabled };
            hostItem.Click += async (s, e) => { await SetHostingAsync(!coopHostEnabled); hostItem.Checked = coopHostEnabled; };
            ctx.Items.Add(hostItem);
            ctx.Items.Add(new ToolStripSeparator());
            ctx.Items.Add("Check for Updates", null, async (s, e) => await RunPatchCheckAsync(false));
            ctx.Items.Add("Report a Bug...", null, async (s, e) => await ReportBugAsync());
            ctx.Items.Add("Record a Capture Session...", null, (s, e) =>
            {
                string cmd = Path.Combine(appRoot, @"installer\Capture-DDO-Offline.cmd");
                if (File.Exists(cmd))
                    Process.Start(new ProcessStartInfo(cmd) { WorkingDirectory = appRoot, UseShellExecute = true });
            });
            ctx.Items.Add(new ToolStripSeparator());
            ctx.Items.Add("Explore Log Folder", null, (s, e) =>
            {
                string logs = Path.Combine(appRoot, "logs");
                if (Directory.Exists(logs)) Process.Start("explorer.exe", logs);
                else MessageBox.Show("No server log yet: it is written when you play.", "DDO Offline Launcher");
            });
            ctx.Items.Add("Explore DDO Offline Folder", null, (s, e) => Process.Start("explorer.exe", appRoot));
            ctx.Items.Add("About...", null, (s, e) => MessageBox.Show(
                "Dungeons & Dragons Offline\nVersion: " + Assembly.GetExecutingAssembly().GetName().Version +
                "\n\nOpen source (GPL-3.0): github.com/" + Repo, "About Dungeons & Dragons Offline"));
            btnMenu.Click += (s, e) => ctx.Show(btnMenu, new Point(0, btnMenu.Height));

            Controls.AddRange(new Control[] { btnComm, btnAcct, btnSupp, btnLang, btnMenu, btnMin, btnQuit });
        }

        private void ReloadAccountName()
        {
            try
            {
                string v = ExtractJsonString(File.ReadAllText(Path.Combine(appRoot, "config.json"), Encoding.UTF8), "account_name");
                if (!string.IsNullOrEmpty(v)) accountName = v;
            }
            catch { }
        }

        private async Task ReportBugAsync()
        {
            var include = MessageBox.Show(this,
                "Include a redacted excerpt of your local play.log for preview on the private report page? Choose No to send only the installed version and system details.",
                "DDO Offline Support", MessageBoxButtons.YesNoCancel, MessageBoxIcon.Question);
            if (include == DialogResult.Cancel) return;
            string output = await Task.Run(() => RunPythonSnippet(
                "from ddo_offline.support import launcher_report; print(launcher_report(" +
                (include == DialogResult.Yes ? "True" : "False") + "))", 15000));
            Uri uri;
            if (Uri.TryCreate(output, UriKind.Absolute, out uri) && uri.Scheme == Uri.UriSchemeHttps)
                OpenUrl(uri.AbsoluteUri);
            else
                MessageBox.Show(this, output.StartsWith("ERROR:") ? output.Substring(6).Trim() :
                    "The support page could not be opened. Use the Discord bug report form.",
                    "DDO Offline Support", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }

        private void BuildPatchPanel()
        {
            pnlPatch = new Panel { Location = new Point(418, 92), Size = new Size(314, 236), BackColor = Color.Transparent, Visible = true };
            patchCanvas = new PictureBox { Dock = DockStyle.Fill, BackColor = Color.Transparent };
            patchCanvas.Paint += (s, e) =>
            {
                // Matches the official patch screen: one "Overall" row (Task / Status / Progress),
                // a status line, and a rounded white bar with a 2px gold border and green fill.
                var g = e.Graphics;
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
                g.DrawString("Task",     fTahoma, Brushes.White, 25, 14);
                g.DrawString("Status",   fTahoma, Brushes.White, 80, 14);
                g.DrawString("Progress", fTahoma, Brushes.White, 216, 14);

                var row = patchRows[0];
                g.DrawString(row.Task, fTahoma, Brushes.White, 25, 32);
                string st = row.Status.Length > 21 ? row.Status.Substring(0, 20) + "..." : row.Status;
                g.DrawString(st, fTahoma, Brushes.White, 80, 32);
                var cell = new Rectangle(213, 32, 70, 14);
                g.FillRectangle(Brushes.White, cell);
                int fw = (int)(cell.Width * (Math.Min(100, Math.Max(0, row.Pct)) / 100.0));
                using (var brCell = new SolidBrush(Color.FromArgb(34, 160, 52)))
                    if (fw > 0) g.FillRectangle(brCell, cell.X, cell.Y, fw, cell.Height);
                g.DrawRectangle(Pens.Gray, cell);
                using (var sfC = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
                    g.DrawString(row.Done ? "done" : (row.Pct + "%"), fTahoma, Brushes.Black, cell, sfC);

                using (var brYellow = new SolidBrush(Color.FromArgb(255, 255, 0)))
                using (var sfMid = new StringFormat(StringFormatFlags.NoWrap) { Alignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter })
                    g.DrawString(patchDetailText, fTahoma, brYellow, new RectangleF(0, 156, 304, 18), sfMid);

                var bar = new RectangleF(12, 196, 280, 22);
                using (var path = RoundedRect(bar, 5f))
                {
                    g.FillPath(Brushes.White, path);
                    float mw = bar.Width * (Math.Min(100, Math.Max(0, patchMainPct)) / 100f);
                    if (mw > 1f)
                    {
                        var chunk = new RectangleF(bar.X, bar.Y, mw, bar.Height);
                        var oldClip = g.Clip;
                        g.SetClip(path);
                        using (var gb = new LinearGradientBrush(chunk, Color.FromArgb(200, 235, 200), Color.FromArgb(200, 235, 200), 0f))
                        {
                            var cb = new ColorBlend(3);
                            cb.Colors = new[] { Color.FromArgb(150, 215, 150), Color.FromArgb(30, 150, 45), Color.FromArgb(225, 245, 225) };
                            cb.Positions = new[] { 0f, 0.55f, 1f };
                            gb.InterpolationColors = cb;
                            g.FillRectangle(gb, chunk);
                        }
                        g.Clip = oldClip;
                    }
                    using (var penGold = new Pen(Color.FromArgb(255, 215, 0), 2f))
                        g.DrawPath(penGold, path);
                }
            };
            pnlPatch.Controls.Add(patchCanvas);
            Controls.Add(pnlPatch);
        }

        private void BuildWorldPanel()
        {
            // Positions match the official world page (panel origin 418,92).
            pnlWorld = new Panel { Location = new Point(418, 92), Size = new Size(314, 248), BackColor = Color.Transparent, Visible = false };

            lblWorldTitle = new Label
            {
                Text = "DDO Offline", Font = fWorldBig, ForeColor = Color.White, BackColor = Color.Transparent,
                Location = new Point(8, 8), Size = new Size(164, 30), AutoEllipsis = true
            };
            var lblSt = new Label
            {
                Text = "Status:", Font = DdoTheme.Ui, ForeColor = Color.White, BackColor = Color.Transparent,
                Location = new Point(8, 44), Size = new Size(42, 16)
            };
            lblUp = new Label
            {
                Text = "UP", Font = DdoTheme.UiBold, ForeColor = DdoTheme.StatusUp, BackColor = Color.Transparent,
                Location = new Point(50, 44), Size = new Size(110, 16)
            };

            // PLAY where the official one is; CO-OP replaces TRANSFER; PANEL sits beside it.
            var btnPlay = art.Button(172, 14, 109, 30, art.ButtonImages("btn_play_small", "PLAY", 109, 30));
            btnPlay.Click += (s, e) => LaunchGame();
            btnCoop = art.Button(172, 60, 109, 30, art.ButtonImages(null, "CO-OP", 109, 30));
            btnCoop.Click += async (s, e) => await SetCoopModeAsync(!coopMode);
            var btnPanel = art.Button(56, 60, 109, 30, art.ButtonImages(null, "PANEL", 109, 30));
            btnPanel.Click += (s, e) => OpenPanel();
            var tips = new ToolTip();
            tips.SetToolTip(btnPlay, "Enter the selected world");
            tips.SetToolTip(btnCoop, "Co-Op: play in the worlds of players who added you");
            tips.SetToolTip(btnPanel, "Server settings and character editor");

            lblLast = new Label
            {
                Text = "Last Played World", Font = fItalic, ForeColor = Color.White, BackColor = Color.Transparent,
                Location = new Point(8, 96), Size = new Size(200, 16)
            };
            pnlCoopLinks = new Panel { Location = new Point(8, 96), Size = new Size(290, 18), BackColor = Color.Transparent, Visible = false };
            var lnkAdd = MakeLink("Add player...", 0, (s, e) => OpenCoopPlayers());
            var lnkMine = MakeLink("My players...", 84, (s, e) => OpenCoopPlayers());
            lnkHosting = MakeLink(HostingText(), 172, async (s, e) => await SetHostingAsync(!coopHostEnabled));
            pnlCoopLinks.Controls.AddRange(new Control[] { lnkAdd, lnkMine, lnkHosting });

            lstWorlds = new DdoList { Location = new Point(22, 118), Size = new Size(262, 124), RightColumn = 152 };
            LoadWorldItems();
            lstWorlds.SelectionChanged += (s, e) => UpdateWorldTitle();
            lstWorlds.ItemActivated += (s, e) => LaunchGame();

            coopRefresh = new Timer { Interval = 30000 };
            coopRefresh.Tick += async (s, e) => { if (coopMode) await LoadCoopListAsync(); };

            pnlWorld.Controls.AddRange(new Control[] { lblWorldTitle, lblSt, lblUp, btnPlay, btnCoop, btnPanel, lblLast, pnlCoopLinks, lstWorlds });
            Controls.Add(pnlWorld);
        }

        private LinkLabel MakeLink(string text, int x, EventHandler click)
        {
            var l = new LinkLabel
            {
                Text = text, Location = new Point(x, 0), AutoSize = true, BackColor = Color.Transparent, Font = DdoTheme.Ui,
                LinkColor = DdoTheme.NewsTitle, ActiveLinkColor = Color.Yellow, VisitedLinkColor = DdoTheme.NewsTitle,
                LinkBehavior = LinkBehavior.HoverUnderline
            };
            l.Click += click;
            return l;
        }

        private string HostingText() { return "Hosting: " + (coopHostEnabled ? "ON" : "OFF"); }

        private void OpenCoopPlayers()
        {
            using (var d = new CoopPlayersDialog(art, RunDdo)) d.ShowDialog(this);
        }

        private void LoadWorldItems()
        {
            lstWorlds.Header = "Available worlds:";
            lstWorlds.HeaderRight = "Last Played:";
            lstWorlds.Items.Clear();
            foreach (var w in worlds) lstWorlds.Items.Add(new DdoListItem { Text = w.Display, Right = w.LastPlayed, Tag = w });
            lstWorlds.SelectedIndex = 0;
            lstWorlds.RefreshItems();
            UpdateWorldTitle();
        }

        private void UpdateWorldTitle()
        {
            var it = lstWorlds.Selected;
            if (it == null) return;
            lblWorldTitle.Text = it.Text;
            bool up = !coopMode || it.Right == "Online";
            lblUp.Text = coopMode ? (up ? "HOSTING" : "OFFLINE") : "UP";
            lblUp.ForeColor = up ? DdoTheme.StatusUp : DdoTheme.StatusDown;
        }

        private async Task SetCoopModeAsync(bool on)
        {
            coopMode = on;
            DdoArt.SetImages(btnCoop, art.ButtonImages(null, on ? "WORLDS" : "CO-OP", 109, 30));
            lblLast.Visible = !on;
            pnlCoopLinks.Visible = on;
            if (!on)
            {
                coopRefresh.Stop();
                LoadWorldItems();
                return;
            }
            lstWorlds.Header = "Co-Op players:";
            lstWorlds.HeaderRight = "Status:";
            lstWorlds.Items.Clear();
            lstWorlds.Items.Add(new DdoListItem { Text = "Loading...", Right = "" });
            lstWorlds.SelectedIndex = -1;
            lstWorlds.RefreshItems();
            lblWorldTitle.Text = "Co-Op";
            lblUp.Text = "";
            await LoadCoopListAsync();
            coopRefresh.Start();
        }

        /// <summary>Hosts that added this player: green when their game is running as a host, red otherwise.</summary>
        private async Task LoadCoopListAsync()
        {
            string json = await Task.Run(() => RunDdo("coop list", 20000));
            if (!coopMode) return;
            string keep = lstWorlds.Selected != null ? lstWorlds.Selected.Text : "";
            lstWorlds.Items.Clear();
            string err = MiniJson.Str(json, "error");
            foreach (string o in MiniJson.Objects(json, "hosts"))
            {
                bool on = MiniJson.Bool(o, "online");
                lstWorlds.Items.Add(new DdoListItem { Text = MiniJson.Str(o, "account"), Right = on ? "Online" : "Offline", RightColor = on ? DdoTheme.StatusUp : DdoTheme.StatusDown });
            }
            if (lstWorlds.Items.Count == 0)
            {
                lstWorlds.Items.Add(new DdoListItem { Text = string.IsNullOrEmpty(err) ? "No one has added you yet." : err, Right = "" });
                lstWorlds.SelectedIndex = -1;
                lblWorldTitle.Text = "Co-Op";
                lblUp.Text = "";
            }
            else
            {
                int idx = lstWorlds.Items.FindIndex(i => i.Text == keep);
                lstWorlds.SelectedIndex = idx >= 0 ? idx : 0;
                UpdateWorldTitle();
            }
            lstWorlds.RefreshItems();
        }

        private async Task SetHostingAsync(bool on)
        {
            await Task.Run(() => RunDdo("coop " + (on ? "host-on" : "host-off"), 15000));
            coopHostEnabled = on;
            if (lnkHosting != null) lnkHosting.Text = HostingText();
        }

        private void OpenPanel()
        {
            try
            {
                Process.Start(new ProcessStartInfo
                {
                    FileName = pyExe,
                    Arguments = "-m ddo_offline panel",
                    WorkingDirectory = appRoot,
                    UseShellExecute = false,
                    CreateNoWindow = true
                });
            }
            catch (Exception ex)
            {
                MessageBox.Show("Could not open the Panel:\n" + ex.Message, "DDO Offline Launcher", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        /// <summary>`python -m ddo_offline &lt;args&gt;`: one JSON line back (account / coop commands).</summary>
        private string RunDdo(string args, int timeoutMs)
        {
            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = pyExe,
                    Arguments = "-m ddo_offline " + args,
                    WorkingDirectory = appRoot,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    UseShellExecute = false,
                    CreateNoWindow = true
                };
                using (var p = Process.Start(psi))
                {
                    var outTask = p.StandardOutput.ReadToEndAsync();
                    var errTask = p.StandardError.ReadToEndAsync();
                    if (!p.WaitForExit(timeoutMs)) { try { p.Kill(); } catch { } return "{\"error\": \"The request timed out.\"}"; }
                    try { Task.WaitAll(new Task[] { outTask, errTask }, 5000); } catch { }
                    string o = outTask.IsCompleted ? outTask.Result.Trim() : "";
                    return o.Length > 0 ? o : "{\"error\": \"No answer from DDO Offline.\"}";
                }
            }
            catch (Exception ex)
            {
                return "{\"error\": \"" + ex.Message.Replace("\\", "/").Replace("\"", "'") + "\"}";
            }
        }

        private void BuildNewsPanel()
        {
            // The official news box: black, Arial, yellow titles, its own dark-red scrollbar.
            rtNews = new RichTextBox
            {
                Location = new Point(445, 352), Size = new Size(256, 188),
                BackColor = Color.Black, ForeColor = Color.White, BorderStyle = BorderStyle.None,
                ReadOnly = true, ScrollBars = RichTextBoxScrollBars.None, DetectUrls = false, TabStop = false,
                Cursor = Cursors.Default
            };
            newsBar = new DdoScrollBar { Location = new Point(705, 341), Size = new Size(16, 200) };
            newsBar.ValueChanged += (s, e) => ScrollNewsTo(newsBar.Value);
            rtNews.VScroll += (s, e) => SyncNewsBar();
            rtNews.Resize += (s, e) => SyncNewsBar();
            rtNews.MouseWheel += (s, e) => SyncNewsBar();
            Controls.Add(rtNews);
            Controls.Add(newsBar);
        }

        private bool syncingNews;

        private int NewsLineHeight { get { return Math.Max(10, fNewsBody.Height); } }

        private void SyncNewsBar()
        {
            if (syncingNews || rtNews == null) return;
            int total = rtNews.GetLineFromCharIndex(Math.Max(0, rtNews.TextLength - 1)) + 1;
            int visible = Math.Max(1, rtNews.ClientSize.Height / NewsLineHeight);
            int first = (int)NativeWin.SendMessage(rtNews.Handle, 0xCE, 0, 0); // EM_GETFIRSTVISIBLELINE
            syncingNews = true;
            newsBar.SetRange(total, visible);
            newsBar.Value = first;
            syncingNews = false;
        }

        private void ScrollNewsTo(int line)
        {
            if (syncingNews) return;
            int first = (int)NativeWin.SendMessage(rtNews.Handle, 0xCE, 0, 0);
            NativeWin.SendMessage(rtNews.Handle, 0xB6, 0, line - first); // EM_LINESCROLL
        }

        private void AppendNews(string title, string dateStr, string body)
        {
            if (InvokeRequired) { Invoke(new Action(() => AppendNews(title, dateStr, body))); return; }
            rtNews.SelectionStart = rtNews.TextLength;
            rtNews.SelectionFont = fNewsTtl;
            rtNews.SelectionColor = Color.FromArgb(245, 212, 72);
            rtNews.AppendText(title + "\r\n");
            if (!string.IsNullOrEmpty(dateStr))
            {
                rtNews.SelectionFont = fItalic;
                rtNews.SelectionColor = Color.FromArgb(200, 200, 214);
                rtNews.SelectionAlignment = HorizontalAlignment.Right;
                rtNews.AppendText(dateStr + "\r\n");
                rtNews.SelectionAlignment = HorizontalAlignment.Left;
            }
            rtNews.SelectionFont = fNewsBody;
            rtNews.SelectionColor = Color.FromArgb(236, 236, 242);
            rtNews.AppendText(body + "\r\n\r\n");
        }

        private async Task LoadGitHubNewsAsync()
        {
            var items = await Task.Run(() =>
            {
                var list = new List<Tuple<string, string, string>>();
                try
                {
                    using (var wc = new WebClient())
                    {
                        wc.Headers.Add("User-Agent", "ddo-offline-launcher/0.2.2");
                        wc.Headers.Add("Accept", "application/vnd.github+json");
                        string json = wc.DownloadString("https://api.github.com/repos/" + Repo + "/commits?per_page=6");
                        var matches = Regex.Matches(json, "\"sha\"\\s*:\\s*\"([0-9a-f]{40})\".*?\"date\"\\s*:\\s*\"([^\"]+)\".*?\"message\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"", RegexOptions.Singleline);
                        foreach (Match m in matches)
                        {
                            string sha = m.Groups[1].Value.Substring(0, 7);
                            string dt = m.Groups[2].Value;
                            try { dt = DateTime.Parse(dt).ToLocalTime().ToString("ddd, dd MMM yyyy HH:mm"); } catch { }
                            string msg = m.Groups[3].Value.Replace("\\n", "\n").Replace("\\r", "").Replace("\\\"", "\"").Replace("\\\\", "\\");
                            string[] lines = msg.Split('\n');
                            string ttl = lines[0].Trim();
                            string body = lines.Length > 1 ? string.Join(" ", lines, 1, lines.Length - 1).Trim() : ("Commit " + sha + " on github.com/" + Repo);
                            if (string.IsNullOrEmpty(body)) body = "Commit " + sha + " on github.com/" + Repo;
                            list.Add(Tuple.Create(ttl, dt, body));
                        }
                    }
                }
                catch { }
                return list;
            });

            rtNews.Clear();
            if (items.Count > 0)
            {
                foreach (var it in items) AppendNews(it.Item1, it.Item2, it.Item3);
            }
            else
            {
                AppendNews(
                    "DDO Offline — Local Server Ready",
                    DateTime.Now.ToString("ddd, dd MMM yyyy"),
                    "All 18 Stormreach & Korthos zones, all VIP unlocks, and the Offline DDO Store (0 DP) are ready locally on 127.0.0.1."
                );
            }
            rtNews.SelectionStart = 0;
            rtNews.ScrollToCaret();
            SyncNewsBar();
        }

        private string RunPythonSnippet(string code, int timeoutMs = 45000)
        {
            var psi = new ProcessStartInfo
            {
                FileName = pyExe,
                Arguments = "-c \"" + code + "\"",
                WorkingDirectory = appRoot,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            using (var p = Process.Start(psi))
            {
                // Read both pipes asynchronously: reading stdout to the end first blocked until Python
                // exited (so the timeout never applied), and an unread stderr pipe can fill and hang it.
                var outTask = p.StandardOutput.ReadToEndAsync();
                var errTask = p.StandardError.ReadToEndAsync();
                if (!p.WaitForExit(timeoutMs))
                {
                    try { p.Kill(); } catch { }
                    return "";
                }
                try { Task.WaitAll(new Task[] { outTask, errTask }, 5000); } catch { }
                return outTask.IsCompleted ? outTask.Result.Trim() : "";
            }
        }

        /// <summary>
        /// Updates replace installer\LauncherApp.cs but the exe was only ever built by Setup, so launcher
        /// fixes never reached players. Rebuild when the source is newer than the running exe: build to a
        /// temp name, then swap (Windows allows renaming a running exe). Takes effect on next start.
        /// </summary>
        private static string RebuildLauncherIfSourceChanged(string root)
        {
            try
            {
                string exe = Assembly.GetExecutingAssembly().Location;
                string src = Path.Combine(root, @"installer\LauncherApp.cs");
                if (string.IsNullOrEmpty(exe) || !File.Exists(src)) return "";
                if (File.GetLastWriteTimeUtc(src) <= File.GetLastWriteTimeUtc(exe)) return "";
                string winDir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
                string csc = Path.Combine(winDir, @"Microsoft.NET\Framework64\v4.0.30319\csc.exe");
                if (!File.Exists(csc)) csc = Path.Combine(winDir, @"Microsoft.NET\Framework\v4.0.30319\csc.exe");
                if (!File.Exists(csc)) return "";
                string ico = Path.Combine(root, @"installer\ddo_offline.ico");
                string newExe = exe + ".new";
                string oldExe = exe + ".old";
                var psi = new ProcessStartInfo
                {
                    FileName = csc,
                    Arguments = "/nologo /target:winexe /optimize+ /out:\"" + newExe + "\"" +
                                (File.Exists(ico) ? " /win32icon:\"" + ico + "\"" : "") +
                                " /reference:System.Windows.Forms.dll /reference:System.Drawing.dll \"" + src + "\"",
                    WorkingDirectory = root,
                    UseShellExecute = false,
                    CreateNoWindow = true
                };
                using (var p = Process.Start(psi))
                {
                    if (!p.WaitForExit(60000)) { try { p.Kill(); } catch { } return ""; }
                    if (p.ExitCode != 0 || !File.Exists(newExe)) return "";
                }
                if (File.Exists(oldExe)) File.Delete(oldExe);
                File.Move(exe, oldExe);
                File.Move(newExe, exe);
                return "Launcher updated (restart it to use the new version).";
            }
            catch
            {
                return "";
            }
        }

        internal static void CleanupOldLauncher()
        {
            try
            {
                string old = Assembly.GetExecutingAssembly().Location + ".old";
                if (File.Exists(old)) File.Delete(old);
            }
            catch { }
        }

        private void RedrawPatch()
        {
            if (InvokeRequired) { Invoke(new Action(RedrawPatch)); return; }
            patchCanvas.Invalidate();
        }

        private async Task RunPatchCheckAsync(bool forceUpdate)
        {
            pnlWorld.Visible = false;
            pnlPatch.Visible = true;
            patchRows[0].Status = "Checking GitHub..."; patchRows[0].Pct = 10; patchRows[0].Done = false; patchRows[0].Active = false;
            patchRows[1].Status = "Querying main...";   patchRows[1].Pct = 40; patchRows[1].Done = false; patchRows[1].Active = true;
            patchRows[2].Status = "Waiting...";         patchRows[2].Pct = 0;  patchRows[2].Done = false; patchRows[2].Active = false;
            patchRows[3].Status = "Waiting...";         patchRows[3].Pct = 0;  patchRows[3].Done = false; patchRows[3].Active = false;
            patchDetailText = "Checking github.com/" + Repo + " for updates...";
            patchMainPct = 15;
            RedrawPatch();

            await Task.Run(() =>
            {
                bool isDevGit = Directory.Exists(Path.Combine(appRoot, ".git"));
                string chkJson = "";
                try { chkJson = RunPythonSnippet("import json; from ddo_offline.updater import check_for_updates; print(json.dumps(check_for_updates().to_dict()))", 30000); } catch { }
                bool ok = chkJson.Contains("\"ok\": true");
                bool avail = chkJson.Contains("\"update_available\": true");
                string rsha = ExtractJsonString(chkJson, "remote_commit");
                if (rsha.Length > 7) rsha = rsha.Substring(0, 7);

                patchRows[1].Status = ok ? ("Commit " + rsha) : "Offline";
                patchRows[1].Pct = 100; patchRows[1].Done = true; patchRows[1].Active = false;

                if (ok && (avail || forceUpdate) && (!isDevGit || forceUpdate))
                {
                    patchRows[0].Status = "Downloading update"; patchRows[0].Pct = 40;
                    patchRows[2].Status = "Fetching GitHub zip..."; patchRows[2].Pct = 50; patchRows[2].Active = true;
                    patchDetailText = "Downloading the latest DDO Offline update ...";
                    patchMainPct = 48;
                    RedrawPatch();

                    string updJson = "";
                    try { updJson = RunPythonSnippet("import json; from ddo_offline.updater import perform_update; print(json.dumps(perform_update(force=" + (forceUpdate ? "True" : "False") + ")))", 180000); } catch { }

                    patchRows[2].Status = "Done!"; patchRows[2].Pct = 100; patchRows[2].Done = true; patchRows[2].Active = false;
                    patchRows[3].Status = "Patching files & zones"; patchRows[3].Pct = 90; patchRows[3].Active = true;
                    patchRows[0].Pct = 92; patchMainPct = 90;
                    patchDetailText = "Updating local code & seeding Stormreach zones...";
                    RedrawPatch();
                    System.Threading.Thread.Sleep(250);

                    // Report what actually happened (it used to say "updated cleanly" even on failure).
                    bool updOk = updJson.Contains("\"ok\": true");
                    int cnt = ExtractJsonInt(updJson, "files_updated", 0);
                    if (updOk)
                    {
                        string rebuilt = RebuildLauncherIfSourceChanged(appRoot);
                        patchRows[3].Status = cnt > 0 ? ("Updated " + cnt + " files!") : "Up to date!";
                        patchRows[0].Status = "Up to date!";
                        patchDetailText = string.IsNullOrEmpty(rebuilt)
                            ? "DDO Offline updated! Your saves were preserved."
                            : "DDO Offline updated! " + rebuilt;
                    }
                    else
                    {
                        string err = ExtractJsonString(updJson, "error");
                        patchRows[3].Status = "Update failed";
                        patchRows[0].Status = "Kept current version";
                        patchDetailText = "Update failed" + (string.IsNullOrEmpty(err) ? " (no response)" : ": " + err);
                        if (patchDetailText.Length > 60) patchDetailText = patchDetailText.Substring(0, 57) + "...";
                    }
                    patchRows[3].Pct = 100; patchRows[3].Done = true; patchRows[3].Active = false;
                    patchRows[0].Pct = 100; patchRows[0].Done = true;
                    patchMainPct = 100;
                    RedrawPatch();
                    System.Threading.Thread.Sleep(updOk ? 450 : 2500);
                }
                else
                {
                    string state = ok ? "Up to date!" : "Couldn't check";
                    patchRows[2].Status = "Done!";       patchRows[2].Pct = 100; patchRows[2].Done = true;
                    patchRows[3].Status = state;         patchRows[3].Pct = 100; patchRows[3].Done = true;
                    patchRows[0].Status = state;         patchRows[0].Pct = 100; patchRows[0].Done = true;
                    patchMainPct = 100;
                    patchDetailText = ok ? "DDO Offline is up to date."
                        : (isDevGit ? "Developer checkout: use git pull." : "Couldn't reach GitHub; playing the installed version.");
                    RedrawPatch();
                    System.Threading.Thread.Sleep(300);
                }
            });

            pnlPatch.Visible = false;
            pnlWorld.Visible = true;
        }

        private void LaunchGame()
        {
            string args;
            var sel = lstWorlds.Selected;
            if (coopMode)
            {
                // Join the selected host's session (only players who added you are listed).
                if (sel == null || sel.Right != "Online")
                {
                    MessageBox.Show(this, sel == null || string.IsNullOrEmpty(sel.Right)
                        ? "Pick a player who is hosting (shown in green)."
                        : sel.Text + " isn't hosting right now. Players show green while their game is running as a Co-Op host.",
                        "Co-Op", MessageBoxButtons.OK, MessageBoxIcon.Information);
                    return;
                }
                args = "-m ddo_offline play --no-update --hidden --join " + sel.Text;
            }
            else
            {
                var w = sel != null ? sel.Tag as WorldItem : null;
                string slug = w != null ? w.Slug : worlds[0].Slug;
                args = "-m ddo_offline play --no-update --hidden --start-zone " + slug + (coopHostEnabled ? " --host" : "");
            }
            try
            {
                // No console window: the server writes to logs\play.log and reports errors in a message box.
                Process.Start(new ProcessStartInfo
                {
                    FileName = pyExe,
                    Arguments = args,
                    WorkingDirectory = appRoot,
                    UseShellExecute = false,
                    CreateNoWindow = true
                });
                Close();
            }
            catch (Exception ex)
            {
                MessageBox.Show("Could not launch DDO Offline:\n" + ex.Message + "\n\nPython: " + pyExe, "DDO Offline Launcher", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private static void OpenUrl(string url)
        {
            try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); } catch { }
        }
    }

    internal static class Program
    {
        [STAThread]
        private static void Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            string exeDir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location) ?? Environment.CurrentDirectory;
            // Support running either from `<AppRoot>\DDO-Offline-Launcher.exe` or `<AppRoot>\dist\DDO-Offline-Launcher.exe`
            string appRoot = Directory.Exists(Path.Combine(exeDir, "ddo_offline"))
                ? exeDir
                : Path.GetFullPath(Path.Combine(exeDir, ".."));

            Application.ThreadException += (s, e) =>
            {
                try { File.WriteAllText(Path.Combine(appRoot, "launcher_error.log"), e.Exception.ToString()); } catch { }
                MessageBox.Show("Launcher error:\n" + e.Exception.Message, "DDO Offline Launcher", MessageBoxButtons.OK, MessageBoxIcon.Error);
            };

            LauncherForm.CleanupOldLauncher();
            int pi = Array.FindIndex(args, a => a.Equals("--preview", StringComparison.OrdinalIgnoreCase));
            string preview = (pi >= 0 && pi + 1 < args.Length) ? args[pi + 1].ToLowerInvariant() : "";
            if (preview == "splash")
            {
                var pf = new LauncherForm(appRoot);
                Application.Run(new SplashForm(pf.DdoInstallDir));
                return;
            }
            if (preview == "patch" || preview == "world")
            {
                var pf = new LauncherForm(appRoot) { PreviewMode = preview };
                Application.Run(pf);
                return;
            }
            bool noSplash = args.Length > 0 && Array.Exists(args, a => a.Equals("--no-splash", StringComparison.OrdinalIgnoreCase));
            var mainForm = new LauncherForm(appRoot);
            if (!noSplash)
            {
                using (var splash = new SplashForm(mainForm.DdoInstallDir))
                {
                    splash.Show();
                    Application.DoEvents();
                    System.Threading.Thread.Sleep(600);
                    splash.Close();
                }
            }
            Application.Run(mainForm);
        }
    }
}
