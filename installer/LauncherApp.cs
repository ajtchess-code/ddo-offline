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

        private readonly string appRoot;
        private readonly string pyExe;
        private readonly string ddoDir;
        private readonly string themeDir;
        private readonly string communityUrl;
        private readonly string supportUrl;
        private readonly string bindHost;
        private readonly int glsPort;

        private readonly Font fWorldBig = new Font("Segoe UI", 16f, FontStyle.Bold);
        private readonly Font fBold     = new Font("Segoe UI", 9f, FontStyle.Bold);
        private readonly Font fReg      = new Font("Segoe UI", 9f, FontStyle.Regular);
        private readonly Font fItalic   = new Font("Segoe UI", 8.5f, FontStyle.Italic);
        private readonly Font fNewsTtl  = new Font("Segoe UI", 9.5f, FontStyle.Bold);
        private readonly Font fNewsBody = new Font("Segoe UI", 8.5f, FontStyle.Regular);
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
        private Label lblWorldTitle;
        private ListBox lstWorlds;
        private RichTextBox rtNews;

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
            communityUrl = "https://github.com/" + Repo;
            supportUrl = "https://github.com/" + Repo + "/issues";
            bindHost = "127.0.0.1";
            glsPort = 8080;

            LoadConfig(ref ddoDir, ref communityUrl, ref supportUrl, ref bindHost, ref glsPort);
            themeDir = !string.IsNullOrEmpty(ddoDir) ? Path.Combine(ddoDir, @"themes\DDO") : "";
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
            // COMMUNITY + SUPPORT only (no ACCOUNT button!)
            var btnComm = MakeImageButton(262, 39, 109, 30, "btn_community_normal.png", "btn_community_over.png", "btn_community_pressed.png", "COMMUNITY");
            var btnSupp = MakeImageButton(378, 39, 109, 30, "btn_support_normal.png",   "btn_support_over.png",   "btn_support_pressed.png",   "SUPPORT");
            btnComm.Click += (s, e) => OpenUrl(communityUrl);
            btnSupp.Click += (s, e) => OpenUrl(supportUrl);

            var btnLang = MakeImageButton(632, 43, 20, 21, "lang_en_normal.png",   "lang_en_over.png",   "lang_en_pressed.png",   "EN", false);
            var btnMenu = MakeImageButton(662, 43, 20, 21, "Menu_Up_normal.png",   "Menu_Up_over.png",   "Menu_Up_pressed.png",   "v",  false);
            var btnMin  = MakeImageButton(692, 43, 20, 21, "Minimize_normal.png",  "Minimize_over.png",  "Minimize_pressed.png",  "-",  false);
            var btnQuit = MakeImageButton(722, 43, 20, 21, "Quit_normal.png",      "Quit_over.png",      "Quit_pressed.png",      "X",  false);

            btnMin.Click  += (s, e) => WindowState = FormWindowState.Minimized;
            btnQuit.Click += (s, e) => Close();

            var ctx = new ContextMenuStrip { BackColor = Color.FromArgb(20, 18, 24), ForeColor = Color.White };
            ctx.Items.Add("Open Web Dashboard (127.0.0.1:" + glsPort + "/ui)", null, (s, e) => OpenUrl("http://" + bindHost + ":" + glsPort + "/ui"));
            ctx.Items.Add("Open Offline DDO Store (0 DP)", null, (s, e) => OpenUrl("http://" + bindHost + ":" + glsPort + "/store/"));
            ctx.Items.Add("Check GitHub for Updates Now", null, async (s, e) => await RunPatchCheckAsync(false));
            ctx.Items.Add("Record a Capture Session (for bug reports)...", null, (s, e) =>
            {
                string cmd = Path.Combine(appRoot, @"installer\Capture-DDO-Offline.cmd");
                if (File.Exists(cmd))
                    Process.Start(new ProcessStartInfo(cmd) { WorkingDirectory = appRoot, UseShellExecute = true });
            });
            ctx.Items.Add("Report a Bug with Discord...", null, async (s, e) =>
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
            });
            ctx.Items.Add("Open Server Log", null, (s, e) =>
            {
                string log = Path.Combine(appRoot, @"logs\play.log");
                if (File.Exists(log)) Process.Start(new ProcessStartInfo(log) { UseShellExecute = true });
                else MessageBox.Show("No server log yet: it is written when you play.", "DDO Offline Launcher");
            });
            ctx.Items.Add("Open DDO Offline Folder", null, (s, e) => Process.Start("explorer.exe", appRoot));
            btnMenu.Click += (s, e) => ctx.Show(btnMenu, new Point(0, btnMenu.Height));

            Controls.AddRange(new Control[] { btnComm, btnSupp, btnLang, btnMenu, btnMin, btnQuit });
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
            pnlWorld = new Panel { Location = new Point(418, 92), Size = new Size(314, 236), BackColor = Color.Transparent, Visible = false };

            lblWorldTitle = new Label
            {
                Text = "DDO Offline", Font = fWorldBig, ForeColor = Color.White, BackColor = Color.Transparent,
                Location = new Point(8, 8), Size = new Size(188, 30)
            };
            var lblSt = new Label
            {
                Text = "Status:", Font = fReg, ForeColor = Color.FromArgb(200, 200, 210), BackColor = Color.Transparent,
                Location = new Point(8, 42), Size = new Size(44, 18)
            };
            var lblUp = new Label
            {
                Text = "UP", Font = fBold, ForeColor = Color.FromArgb(46, 204, 86), BackColor = Color.Transparent,
                Location = new Point(52, 42), Size = new Size(60, 18)
            };

            // Official PLAY button ONLY (no TRANSFER button!)
            var btnPlay = MakeImageButton(196, 12, 109, 30, "btn_play_small_normal.png", "btn_play_small_over.png", "btn_play_small_pressed.png", "PLAY");
            btnPlay.Click += (s, e) => LaunchGame();

            var lblLast = new Label
            {
                Text = "Last Played World", Font = fItalic, ForeColor = Color.FromArgb(210, 210, 220), BackColor = Color.Transparent,
                Location = new Point(8, 72), Size = new Size(160, 18)
            };
            var lblCols = new Label
            {
                Text = "Available worlds:                 Last Played:", Font = fReg, ForeColor = Color.FromArgb(215, 215, 225), BackColor = Color.Black,
                Location = new Point(8, 96), Size = new Size(298, 20)
            };

            lstWorlds = new ListBox
            {
                Location = new Point(8, 116), Size = new Size(298, 110),
                BackColor = Color.Black, ForeColor = Color.White, BorderStyle = BorderStyle.FixedSingle,
                DrawMode = DrawMode.OwnerDrawFixed, ItemHeight = 21
            };
            foreach (var w in worlds) lstWorlds.Items.Add(w.Display);
            lstWorlds.SelectedIndex = 0;
            lstWorlds.DrawItem += (s, e) =>
            {
                if (e.Index < 0 || e.Index >= worlds.Count) return;
                var w = worlds[e.Index];
                bool sel = (e.State & DrawItemState.Selected) != 0;
                using (var bg = new SolidBrush(sel ? Color.FromArgb(0, 100, 0) : Color.Black))  // #006400, as in DDO.qss
                    e.Graphics.FillRectangle(bg, e.Bounds);
                e.Graphics.DrawString(w.Display, sel ? fBold : fReg, Brushes.White, e.Bounds.X + 4, e.Bounds.Y + 2);
                if (!string.IsNullOrEmpty(w.LastPlayed))
                    e.Graphics.DrawString(w.LastPlayed, fReg, Brushes.White, e.Bounds.X + 168, e.Bounds.Y + 2);
            };
            lstWorlds.SelectedIndexChanged += (s, e) =>
            {
                if (lstWorlds.SelectedIndex >= 0 && lstWorlds.SelectedIndex < worlds.Count)
                    lblWorldTitle.Text = worlds[lstWorlds.SelectedIndex].Display;
            };
            lstWorlds.DoubleClick += (s, e) => LaunchGame();

            pnlWorld.Controls.AddRange(new Control[] { lblWorldTitle, lblSt, lblUp, btnPlay, lblLast, lblCols, lstWorlds });
            Controls.Add(pnlWorld);
        }

        private void BuildNewsPanel()
        {
            rtNews = new RichTextBox
            {
                Location = new Point(424, 348), Size = new Size(300, 200),
                BackColor = Color.Black, ForeColor = Color.White, BorderStyle = BorderStyle.None,
                ReadOnly = true, ScrollBars = RichTextBoxScrollBars.Vertical, DetectUrls = false
            };
            Controls.Add(rtNews);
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
            int idx = Math.Max(0, lstWorlds.SelectedIndex);
            string slug = worlds[idx].Slug;
            try
            {
                // No console window: the server writes to logs\play.log and reports errors in a message box.
                Process.Start(new ProcessStartInfo
                {
                    FileName = pyExe,
                    Arguments = "-m ddo_offline play --no-update --hidden --start-zone " + slug,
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
