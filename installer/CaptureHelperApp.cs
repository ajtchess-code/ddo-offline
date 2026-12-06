// DDO Capture Helper — Standalone Admin Packet Capture & Task Checklist App (GPL-3.0)
// Pure native .NET WinForms executable compiled with Windows' built-in csc.exe.
// Always runs elevated (requireAdministrator) so Windows pktmon works with zero extra prompts.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Security.Principal;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("DDO Capture Helper")]
[assembly: AssemblyDescription("Simple admin capture helper for ajtchess-code/ddo-captures & ddo-offline")]
[assembly: AssemblyCompany("DDO Offline Open-Source Contributors")]
[assembly: AssemblyProduct("DDO Capture Helper")]
[assembly: AssemblyCopyright("GNU General Public License v3.0 (GPL-3.0-or-later)")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

namespace DdoCaptureHelper
{
    internal sealed class CaptureTaskItem
    {
        public string Id = "";
        public string Category = "";
        public string Title = "";
        public string Instructions = "";
        public string Priority = "medium";
        public string Status = "missing";
        public string Session = "";
        public string CompletedAt = "";
        public List<string> Tags = new List<string>();
    }

    internal sealed class MarkerEntry
    {
        public double t;
        public string text;
    }

    internal sealed class CaptureHelperForm : Form
    {
        private const string EngineRepo = "ajtchess-code/ddo-offline";
        private const string DefaultCapturesRepo = "ajtchess-code/ddo-captures";
        private const string PythonEmbedUrl = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip";

        // DDO crimson & gold dark palette
        private static readonly Color C_BG      = Color.FromArgb(14, 14, 20);
        private static readonly Color C_PANEL   = Color.FromArgb(22, 22, 32);
        private static readonly Color C_CARD    = Color.FromArgb(28, 28, 40);
        private static readonly Color C_INPUT   = Color.FromArgb(11, 11, 17);
        private static readonly Color C_GOLD    = Color.FromArgb(217, 164, 65);
        private static readonly Color C_GDIM    = Color.FromArgb(138, 104, 42);
        private static readonly Color C_CRIM    = Color.FromArgb(156, 22, 22);
        private static readonly Color C_GREEN   = Color.FromArgb(36, 138, 76);
        private static readonly Color C_GREEN_H = Color.FromArgb(46, 166, 94);
        private static readonly Color C_TEXT    = Color.FromArgb(236, 234, 244);
        private static readonly Color C_MUTED   = Color.FromArgb(168, 162, 184);
        private static readonly Color C_OK      = Color.FromArgb(92, 214, 133);
        private static readonly Color C_WARN    = Color.FromArgb(242, 184, 75);
        private static readonly Color C_ERR     = Color.FromArgb(235, 92, 92);

        private readonly Font fTitle = new Font("Georgia", 14.5f, FontStyle.Bold);
        private readonly Font fH2    = new Font("Georgia", 11.5f, FontStyle.Bold);
        private readonly Font fBody  = new Font("Segoe UI", 9.5f, FontStyle.Regular);
        private readonly Font fBold  = new Font("Segoe UI", 9.5f, FontStyle.Bold);
        private readonly Font fSmall = new Font("Segoe UI", 8.5f, FontStyle.Regular);
        private readonly Font fMono  = new Font("Consolas", 8.5f, FontStyle.Regular);

        private readonly string helperRoot;
        private readonly string pythonDir;
        private readonly string appDir;
        private readonly string rawCapDir;
        private readonly string tokenFile;
        private readonly string settingsFile;
        private string targetRepo = DefaultCapturesRepo;
        private string githubUser = "";
        private string ddoInstallDir = "";

        private List<CaptureTaskItem> allTasks = new List<CaptureTaskItem>();
        private List<CaptureTaskItem> visibleTasks = new List<CaptureTaskItem>();
        private CaptureTaskItem selectedTask = null;
        private string selectedCategory = "__ALL__";

        // Recording state
        private bool isRecording = false;
        private bool isBusy = false;
        private DateTime recordStartUtc;
        private string activeEtlPath = "";
        private string activePcapPath = "";
        private Process dumpcapProc = null;
        private bool usingPktmon = true;
        private readonly List<MarkerEntry> markers = new List<MarkerEntry>();
        private Timer recordTimer;

        // Controls
        private Label lblSummary, lblAdminBadge, lblGithubStatus, lblTaskTitle, lblTaskMeta, lblRecStatus;
        private TextBox txtSearch, txtInstructions, txtMarkerNote, txtLog;
        private CheckBox chkMissingOnly;
        private ListBox lstCategories, lstTasks;
        private Button btnConnectGh, btnRefresh, btnLaunchDdo, btnShortcut, btnSetupDeps;
        private Button btnStartCap, btnDropMarker, btnStopUpload, btnCancelCap;
        private ProgressBar prgBusy;

        public CaptureHelperForm()
        {
            ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072; // TLS 1.2
            DoubleBuffered = true;

            helperRoot = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "DDO-Capture-Helper"
            );
            pythonDir = Path.Combine(helperRoot, "python");
            appDir = Path.Combine(helperRoot, "app");
            rawCapDir = Path.Combine(helperRoot, "raw_captures");
            string appDataCfg = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                "ddo-offline"
            );
            tokenFile = Path.Combine(appDataCfg, "github_token");
            settingsFile = Path.Combine(helperRoot, "settings.json");

            LoadSettings();
            ddoInstallDir = FindDdoInstall();

            Text = "DDO Capture Helper — Missing Captures & Auto-Uploader";
            Size = new Size(1160, 740);
            MinimumSize = new Size(980, 640);
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = C_BG;
            ForeColor = C_TEXT;

            try { Icon = Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location); } catch { }

            BuildLayout();

            recordTimer = new Timer();
            recordTimer.Interval = 500;
            recordTimer.Tick += (s, e) => UpdateRecordingTimer();

            FormClosing += (s, e) =>
            {
                if (isRecording)
                {
                    var res = MessageBox.Show(
                        "A capture is currently recording. Stop and discard it before closing?",
                        "DDO Capture Helper",
                        MessageBoxButtons.YesNo,
                        MessageBoxIcon.Warning
                    );
                    if (res != DialogResult.Yes) { e.Cancel = true; return; }
                    StopPacketCaptureRaw(convert: false);
                }
            };

            Shown += async (s, e) => await InitializeAsync();
        }

        private void BuildLayout()
        {
            // Top header bar
            Panel top = new Panel { Dock = DockStyle.Top, Height = 74, BackColor = C_PANEL };
            top.Paint += (s, e) =>
            {
                using (var br = new LinearGradientBrush(top.ClientRectangle, Color.FromArgb(46, 14, 16), C_PANEL, LinearGradientMode.Horizontal))
                    e.Graphics.FillRectangle(br, top.ClientRectangle);
                using (var p = new Pen(C_GDIM, 1))
                    e.Graphics.DrawLine(p, 0, top.Height - 1, top.Width, top.Height - 1);
            };
            Controls.Add(top);

            Label lblHead = new Label
            {
                Text = "DDO CAPTURE HELPER",
                Font = fTitle,
                ForeColor = C_GOLD,
                AutoSize = true,
                Location = new Point(16, 12),
                BackColor = Color.Transparent
            };
            top.Controls.Add(lblHead);

            lblSummary = new Label
            {
                Text = "Initializing...",
                Font = fSmall,
                ForeColor = C_MUTED,
                AutoSize = true,
                Location = new Point(18, 44),
                BackColor = Color.Transparent
            };
            top.Controls.Add(lblSummary);

            bool admin = IsAdministrator();
            lblAdminBadge = new Label
            {
                Text = admin ? "ADMIN READY" : "NOT ADMIN",
                Font = fBold,
                ForeColor = admin ? C_OK : C_ERR,
                AutoSize = true,
                Location = new Point(290, 18),
                BackColor = Color.Transparent
            };
            top.Controls.Add(lblAdminBadge);

            lblGithubStatus = new Label
            {
                Text = "GitHub: Not connected",
                Font = fSmall,
                ForeColor = C_WARN,
                AutoSize = true,
                Location = new Point(405, 19),
                BackColor = Color.Transparent
            };
            top.Controls.Add(lblGithubStatus);

            FlowLayoutPanel topBtns = new FlowLayoutPanel
            {
                Dock = DockStyle.Right,
                Width = 530,
                FlowDirection = FlowDirection.RightToLeft,
                Padding = new Padding(8, 18, 12, 8),
                BackColor = Color.Transparent
            };
            top.Controls.Add(topBtns);

            btnConnectGh = MakeButton("GitHub Login", C_CRIM, 112);
            btnConnectGh.Click += async (s, e) => await ShowGitHubDialogAsync();

            btnRefresh = MakeButton("Refresh List", C_CARD, 102);
            btnRefresh.Click += async (s, e) => await RefreshTasksAsync();

            btnLaunchDdo = MakeButton("Launch DDO", C_CARD, 102);
            btnLaunchDdo.Click += (s, e) => LaunchOfficialDdo();

            btnSetupDeps = MakeButton("Update Tools", C_CARD, 102);
            btnSetupDeps.Click += async (s, e) => await EnsureDependenciesAsync(forceUpdate: true);

            btnShortcut = MakeButton("Shortcut", C_CARD, 80);
            btnShortcut.Click += (s, e) => InstallSelfAndShortcuts();

            topBtns.Controls.Add(btnConnectGh);
            topBtns.Controls.Add(btnRefresh);
            topBtns.Controls.Add(btnLaunchDdo);
            topBtns.Controls.Add(btnSetupDeps);
            topBtns.Controls.Add(btnShortcut);

            // Main 3-column container
            TableLayoutPanel main = new TableLayoutPanel
            {
                Dock = DockStyle.Fill,
                ColumnCount = 3,
                RowCount = 1,
                BackColor = C_BG,
                Padding = new Padding(10)
            };
            main.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 265));
            main.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 48));
            main.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 52));
            main.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            Controls.Add(main);
            main.BringToFront();

            // Column 1: Categories
            Panel pCat = MakeCardPanel("1. CATEGORIES");
            lstCategories = new ListBox
            {
                Dock = DockStyle.Fill,
                BackColor = C_INPUT,
                ForeColor = C_TEXT,
                Font = fBody,
                BorderStyle = BorderStyle.None,
                IntegralHeight = false,
                ItemHeight = 24
            };
            lstCategories.SelectedIndexChanged += (s, e) => OnCategorySelected();
            pCat.Controls.Add(lstCategories);
            lstCategories.BringToFront();
            main.Controls.Add(pCat, 0, 0);

            // Column 2: Tasks
            Panel pTasks = MakeCardPanel("2. MISSING CAPTURE TASKS");
            Panel filterBar = new Panel { Dock = DockStyle.Top, Height = 64, BackColor = C_PANEL, Padding = new Padding(0, 4, 0, 6) };
            txtSearch = new TextBox
            {
                Dock = DockStyle.Top,
                BackColor = C_INPUT,
                ForeColor = C_TEXT,
                Font = fBody,
                BorderStyle = BorderStyle.FixedSingle
            };
            txtSearch.TextChanged += (s, e) => ApplyTaskFilter();
            Label lblSearchHint = new Label
            {
                Text = "Filter (e.g. fireball, reaper, longsword, level, bank):",
                Font = fSmall,
                ForeColor = C_MUTED,
                Dock = DockStyle.Top,
                Height = 18
            };
            chkMissingOnly = new CheckBox
            {
                Text = "Show missing captures only",
                Checked = true,
                ForeColor = C_GOLD,
                Font = fSmall,
                Dock = DockStyle.Bottom,
                Height = 22
            };
            chkMissingOnly.CheckedChanged += (s, e) => ApplyTaskFilter();
            filterBar.Controls.Add(chkMissingOnly);
            filterBar.Controls.Add(txtSearch);
            filterBar.Controls.Add(lblSearchHint);

            lstTasks = new ListBox
            {
                Dock = DockStyle.Fill,
                BackColor = C_INPUT,
                ForeColor = C_TEXT,
                Font = fBody,
                BorderStyle = BorderStyle.None,
                IntegralHeight = false,
                ItemHeight = 24
            };
            lstTasks.SelectedIndexChanged += (s, e) => OnTaskSelected();

            pTasks.Controls.Add(lstTasks);
            pTasks.Controls.Add(filterBar);
            lstTasks.BringToFront();
            main.Controls.Add(pTasks, 1, 0);

            // Column 3: Details + Start / Complete & Upload + Log
            Panel pAct = MakeCardPanel("3. RECORD & AUTO-UPLOAD");

            Panel detailBox = new Panel { Dock = DockStyle.Top, Height = 320, BackColor = C_PANEL };

            lblTaskTitle = new Label
            {
                Text = "Select a capture task on the left",
                Font = fH2,
                ForeColor = C_GOLD,
                Location = new Point(4, 4),
                Size = new Size(440, 28),
                AutoEllipsis = true
            };
            lblTaskMeta = new Label
            {
                Text = "Category: -  |  Priority: -  |  Status: -",
                Font = fSmall,
                ForeColor = C_MUTED,
                Location = new Point(4, 34),
                Size = new Size(440, 20)
            };

            txtInstructions = new TextBox
            {
                Location = new Point(4, 60),
                Size = new Size(430, 82),
                Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right,
                Multiline = true,
                ReadOnly = true,
                BackColor = C_INPUT,
                ForeColor = C_TEXT,
                Font = fBody,
                BorderStyle = BorderStyle.FixedSingle,
                ScrollBars = ScrollBars.Vertical,
                Text = "1. Log into the official DDO server (click 'Launch DDO' above).\r\n" +
                       "2. Pick any missing capture task from the list.\r\n" +
                       "3. Press 'START CAPTURE', do the action in-game, then press 'COMPLETE & UPLOAD'."
            };

            lblRecStatus = new Label
            {
                Text = "Ready to record (Windows pktmon)",
                Font = fBold,
                ForeColor = C_MUTED,
                Location = new Point(4, 152),
                Size = new Size(430, 22),
                Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right
            };

            btnStartCap = MakeBigButton("1. START CAPTURE", C_GREEN, new Point(4, 180), new Size(210, 44));
            btnStartCap.Click += (s, e) => StartCaptureForSelectedTask();

            btnStopUpload = MakeBigButton("2. COMPLETE && UPLOAD", C_GOLD, new Point(222, 180), new Size(212, 44));
            btnStopUpload.ForeColor = Color.FromArgb(18, 16, 22);
            btnStopUpload.Enabled = false;
            btnStopUpload.Click += async (s, e) => await CompleteAndUploadAsync();

            txtMarkerNote = new TextBox
            {
                Location = new Point(4, 236),
                Size = new Size(210, 26),
                BackColor = C_INPUT,
                ForeColor = C_TEXT,
                Font = fBody,
                BorderStyle = BorderStyle.FixedSingle
            };
            btnDropMarker = MakeButton("Drop Marker", C_CARD, 110);
            btnDropMarker.Location = new Point(222, 235);
            btnDropMarker.Height = 28;
            btnDropMarker.Enabled = false;
            btnDropMarker.Click += (s, e) => DropTimestampMarker();

            btnCancelCap = MakeButton("Discard", C_CRIM, 94);
            btnCancelCap.Location = new Point(340, 235);
            btnCancelCap.Height = 28;
            btnCancelCap.Enabled = false;
            btnCancelCap.Click += (s, e) => CancelActiveCapture();

            prgBusy = new ProgressBar
            {
                Location = new Point(4, 276),
                Size = new Size(430, 16),
                Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right,
                Style = ProgressBarStyle.Continuous,
                Visible = false
            };

            Label lblLogTitle = new Label
            {
                Text = "ACTIVITY LOG",
                Font = fSmall,
                ForeColor = C_GOLD,
                Location = new Point(4, 298),
                AutoSize = true
            };

            detailBox.Controls.AddRange(new Control[]
            {
                lblTaskTitle, lblTaskMeta, txtInstructions, lblRecStatus,
                btnStartCap, btnStopUpload, txtMarkerNote, btnDropMarker, btnCancelCap,
                prgBusy, lblLogTitle
            });

            txtLog = new TextBox
            {
                Dock = DockStyle.Fill,
                Multiline = true,
                ReadOnly = true,
                BackColor = C_INPUT,
                ForeColor = Color.FromArgb(208, 222, 212),
                Font = fMono,
                BorderStyle = BorderStyle.FixedSingle,
                ScrollBars = ScrollBars.Vertical
            };

            pAct.Controls.Add(txtLog);
            pAct.Controls.Add(detailBox);
            txtLog.BringToFront();
            main.Controls.Add(pAct, 2, 0);
        }

        private Panel MakeCardPanel(string title)
        {
            Panel outer = new Panel
            {
                Dock = DockStyle.Fill,
                BackColor = C_PANEL,
                Padding = new Padding(10),
                Margin = new Padding(5)
            };
            Label hdr = new Label
            {
                Text = title,
                Font = fBold,
                ForeColor = C_GOLD,
                Dock = DockStyle.Top,
                Height = 26
            };
            outer.Controls.Add(hdr);
            return outer;
        }

        private Button MakeButton(string text, Color bg, int width)
        {
            Button b = new Button
            {
                Text = text,
                Width = width,
                Height = 32,
                FlatStyle = FlatStyle.Flat,
                BackColor = bg,
                ForeColor = C_TEXT,
                Font = fSmall,
                Cursor = Cursors.Hand,
                Margin = new Padding(4, 0, 0, 0)
            };
            b.FlatAppearance.BorderColor = C_GDIM;
            b.FlatAppearance.BorderSize = 1;
            return b;
        }

        private Button MakeBigButton(string text, Color bg, Point loc, Size sz)
        {
            Button b = new Button
            {
                Text = text,
                Location = loc,
                Size = sz,
                FlatStyle = FlatStyle.Flat,
                BackColor = bg,
                ForeColor = Color.White,
                Font = fBold,
                Cursor = Cursors.Hand
            };
            b.FlatAppearance.BorderColor = C_GDIM;
            b.FlatAppearance.BorderSize = 1;
            return b;
        }

        private void Log(string msg)
        {
            if (InvokeRequired) { BeginInvoke((Action)(() => Log(msg))); return; }
            txtLog.AppendText("[" + DateTime.Now.ToString("HH:mm:ss") + "] " + msg + "\r\n");
        }

        private void SetBusy(bool busy, string statusText = null)
        {
            if (InvokeRequired) { BeginInvoke((Action)(() => SetBusy(busy, statusText))); return; }
            isBusy = busy;
            prgBusy.Visible = busy;
            prgBusy.Style = busy ? ProgressBarStyle.Marquee : ProgressBarStyle.Continuous;
            btnRefresh.Enabled = !busy && !isRecording;
            btnSetupDeps.Enabled = !busy && !isRecording;
            btnConnectGh.Enabled = !busy && !isRecording;
            btnStartCap.Enabled = !busy && !isRecording && selectedTask != null;
            btnStopUpload.Enabled = !busy && isRecording;
            btnDropMarker.Enabled = !busy && isRecording;
            btnCancelCap.Enabled = !busy && isRecording;
            if (statusText != null) lblRecStatus.Text = statusText;
        }

        private async Task InitializeAsync()
        {
            Directory.CreateDirectory(helperRoot);
            Directory.CreateDirectory(rawCapDir);

            Log("DDO Capture Helper started (" + (IsAdministrator() ? "Administrator" : "Standard user") + ").");
            if (!string.IsNullOrEmpty(ddoInstallDir))
                Log("Detected DDO install: " + ddoInstallDir);
            else
                Log("Official DDO install not auto-detected yet (you can still capture manually).");

            if (File.Exists(Path.Combine(Environment.SystemDirectory, "pktmon.exe")))
            {
                usingPktmon = true;
                Log("Windows pktmon detected (ready for live UDP capture).");
            }
            else if (FindDumpcap() != null)
            {
                usingPktmon = false;
                Log("Wireshark dumpcap detected.");
            }
            else
            {
                Log("WARNING: Neither pktmon nor dumpcap found. Windows 10 2004+ / Windows 11 is required.");
            }

            await VerifyGitHubTokenAsync();
            await EnsureDependenciesAsync(forceUpdate: false);
            await RefreshTasksAsync();
        }

        // ------------------------------------------------------------------ Dependency auto-installer

        private string GetPythonExe()
        {
            string embedded = Path.Combine(pythonDir, "python.exe");
            if (File.Exists(embedded)) return embedded;
            return null;
        }

        private string GetAppRoot()
        {
            // If running directly from a cloned repo (dev mode), use it if helper app isn't installed
            string installed = Path.Combine(appDir, "ddo_offline");
            if (Directory.Exists(installed)) return appDir;
            string exeDir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location) ?? "";
            DirectoryInfo parentInfo = !string.IsNullOrEmpty(exeDir) ? Directory.GetParent(exeDir) : null;
            string parent = parentInfo != null ? parentInfo.FullName : "";
            if (!string.IsNullOrEmpty(parent) && Directory.Exists(Path.Combine(parent, "ddo_offline"))) return parent;
            return appDir;
        }

        private async Task EnsureDependenciesAsync(bool forceUpdate)
        {
            bool needPy = !File.Exists(Path.Combine(pythonDir, "python.exe"));
            bool needApp = forceUpdate || !Directory.Exists(Path.Combine(appDir, "ddo_offline"));
            if (!needPy && !needApp)
            {
                Log("Capture decoder & Python runtime ready.");
                return;
            }

            SetBusy(true, "Installing required capture tools...");
            try
            {
                await Task.Run(() =>
                {
                    if (needPy)
                    {
                        Log("Downloading portable Python 3.12 runtime (~10 MB)...");
                        Directory.CreateDirectory(pythonDir);
                        string pyZip = Path.Combine(helperRoot, "python_embed.zip");
                        DownloadFile(PythonEmbedUrl, pyZip);
                        ExtractZipOverwrite(pyZip, pythonDir);
                        TryDelete(pyZip);
                        // Ensure ._pth allows importing ddo_offline
                        foreach (string pth in Directory.GetFiles(pythonDir, "python*._pth"))
                        {
                            string txt = File.ReadAllText(pth);
                            if (!txt.Contains("import site"))
                                File.AppendAllText(pth, "\r\nimport site\r\n");
                            if (!txt.Contains(appDir))
                                File.AppendAllText(pth, appDir + "\r\n");
                        }
                        Log("Portable Python 3.12 installed.");
                    }

                    if (needApp)
                    {
                        Log("Downloading latest DDO decoder from GitHub (" + EngineRepo + ")...");
                        string zipPath = Path.Combine(helperRoot, "ddo_offline_main.zip");
                        string tmpExtract = Path.Combine(helperRoot, "_extract_tmp");
                        DownloadFile("https://github.com/" + EngineRepo + "/archive/refs/heads/main.zip", zipPath);
                        if (Directory.Exists(tmpExtract)) Directory.Delete(tmpExtract, true);
                        ZipFile.ExtractToDirectory(zipPath, tmpExtract);
                        string[] dirs = Directory.GetDirectories(tmpExtract);
                        if (dirs.Length == 0) throw new Exception("Downloaded archive was empty.");
                        if (Directory.Exists(appDir)) Directory.Delete(appDir, true);
                        Directory.Move(dirs[0], appDir);
                        if (Directory.Exists(tmpExtract)) Directory.Delete(tmpExtract, true);
                        TryDelete(zipPath);
                        Log("DDO decoder & capture scripts installed to " + appDir);
                    }
                });
            }
            catch (Exception ex)
            {
                Log("Dependency setup error: " + ex.Message);
            }
            finally
            {
                SetBusy(false, "Ready to record");
            }
        }

        // ------------------------------------------------------------------ GitHub auth & tasks sync

        private string ReadToken()
        {
            foreach (string env in new[] { "DDO_CAPTURES_TOKEN", "GITHUB_TOKEN", "GH_TOKEN" })
            {
                string val = Environment.GetEnvironmentVariable(env);
                if (!string.IsNullOrWhiteSpace(val)) return val.Trim();
            }
            if (File.Exists(tokenFile))
            {
                string t = File.ReadAllText(tokenFile).Trim();
                if (!string.IsNullOrEmpty(t)) return t;
            }
            return "";
        }

        private void SaveToken(string tok)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(tokenFile));
            File.WriteAllText(tokenFile, tok.Trim(), Encoding.UTF8);
        }

        private async Task VerifyGitHubTokenAsync()
        {
            string tok = ReadToken();
            if (string.IsNullOrEmpty(tok))
            {
                githubUser = "";
                lblGithubStatus.Text = "GitHub: Click 'GitHub Login' to auto-upload";
                lblGithubStatus.ForeColor = C_WARN;
                return;
            }
            try
            {
                string user = await Task.Run(() => FetchGitHubUsername(tok));
                githubUser = user;
                lblGithubStatus.Text = "GitHub: @" + user + " -> " + targetRepo;
                lblGithubStatus.ForeColor = C_OK;
                Log("Connected to GitHub as @" + user + " (target: " + targetRepo + ").");
            }
            catch (Exception ex)
            {
                githubUser = "";
                lblGithubStatus.Text = "GitHub: Token invalid (click GitHub Login)";
                lblGithubStatus.ForeColor = C_ERR;
                Log("GitHub auth check failed: " + ex.Message);
            }
        }

        private string FetchGitHubUsername(string tok)
        {
            string json = HttpGet("https://api.github.com/user", tok);
            var ser = new JavaScriptSerializer();
            var obj = ser.Deserialize<Dictionary<string, object>>(json);
            if (obj != null && obj.ContainsKey("login"))
                return Convert.ToString(obj["login"]);
            throw new Exception("Unexpected response from GitHub /user");
        }

        private async Task ShowGitHubDialogAsync()
        {
            using (Form dlg = new Form())
            {
                dlg.Text = "Connect to GitHub";
                dlg.Size = new Size(540, 320);
                dlg.StartPosition = FormStartPosition.CenterParent;
                dlg.FormBorderStyle = FormBorderStyle.FixedDialog;
                dlg.MaximizeBox = false;
                dlg.MinimizeBox = false;
                dlg.BackColor = C_PANEL;
                dlg.ForeColor = C_TEXT;

                Label lbl = new Label
                {
                    Location = new Point(16, 14),
                    Size = new Size(495, 84),
                    Font = fBody,
                    ForeColor = C_TEXT,
                    Text = "To pull the live missing-captures list from " + DefaultCapturesRepo + " and auto-upload your captures:\r\n" +
                           "1. Click 'Open GitHub Token Page' below and create a Personal Access Token with 'repo' (Contents: Read & Write) permission.\r\n" +
                           "2. Paste your token below (stored locally in %APPDATA%\\ddo-offline\\github_token)."
                };

                Button btnOpen = MakeButton("Open GitHub Token Page", C_CARD, 180);
                btnOpen.Location = new Point(16, 102);
                btnOpen.Click += (s, e) =>
                {
                    Process.Start(new ProcessStartInfo
                    {
                        FileName = "https://github.com/settings/tokens/new?description=DDO%20Capture%20Helper&scopes=repo",
                        UseShellExecute = true
                    });
                };

                Label lblTok = new Label { Text = "GitHub Token:", Location = new Point(16, 146), AutoSize = true, Font = fBold, ForeColor = C_GOLD };
                TextBox txtTok = new TextBox
                {
                    Location = new Point(16, 168),
                    Size = new Size(492, 26),
                    BackColor = C_INPUT,
                    ForeColor = C_TEXT,
                    Font = fMono,
                    UseSystemPasswordChar = true,
                    Text = ReadToken()
                };

                Label lblRepo = new Label { Text = "Target Captures Repo (owner/repo):", Location = new Point(16, 202), AutoSize = true, Font = fBold, ForeColor = C_GOLD };
                TextBox txtRepo = new TextBox
                {
                    Location = new Point(16, 224),
                    Size = new Size(492, 26),
                    BackColor = C_INPUT,
                    ForeColor = C_TEXT,
                    Font = fMono,
                    Text = targetRepo
                };

                Button btnSave = MakeButton("Save & Connect", C_GREEN, 130);
                btnSave.Location = new Point(280, 260);
                btnSave.DialogResult = DialogResult.OK;

                Button btnCancel = MakeButton("Cancel", C_CARD, 90);
                btnCancel.Location = new Point(418, 260);
                btnCancel.DialogResult = DialogResult.Cancel;

                dlg.Controls.AddRange(new Control[] { lbl, btnOpen, lblTok, txtTok, lblRepo, txtRepo, btnSave, btnCancel });
                dlg.AcceptButton = btnSave;
                dlg.CancelButton = btnCancel;

                if (dlg.ShowDialog(this) == DialogResult.OK)
                {
                    string tok = txtTok.Text.Trim();
                    string repo = txtRepo.Text.Trim();
                    if (!string.IsNullOrEmpty(repo)) targetRepo = repo;
                    SaveSettings();
                    if (!string.IsNullOrEmpty(tok)) SaveToken(tok);
                    await VerifyGitHubTokenAsync();
                    await RefreshTasksAsync();
                }
            }
        }

        private async Task RefreshTasksAsync()
        {
            SetBusy(true, "Syncing missing capture tasks from GitHub...");
            try
            {
                string tok = ReadToken();
                List<CaptureTaskItem> loaded = await Task.Run(() => FetchTasksBestSource(tok));
                if (loaded != null && loaded.Count > 0)
                {
                    allTasks = loaded;
                    PopulateCategories();
                    ApplyTaskFilter();
                    int done = 0;
                    foreach (var t in allTasks) if (t.Status == "done") done++;
                    int missing = allTasks.Count - done;
                    lblSummary.Text = missing + " missing  ·  " + done + " completed  ·  " + allTasks.Count + " total tasks  (" + targetRepo + ")";
                    Log("Loaded " + allTasks.Count + " tasks (" + missing + " missing, " + done + " completed).");
                }
                else
                {
                    Log("Could not load capture tasks catalog.");
                }
            }
            catch (Exception ex)
            {
                Log("Task sync error: " + ex.Message);
            }
            finally
            {
                SetBusy(false, isRecording ? lblRecStatus.Text : "Ready to record");
            }
        }

        private List<CaptureTaskItem> FetchTasksBestSource(string tok)
        {
            // 1. Live private repo tasks/capture_tasks.json (ajtchess-code/ddo-captures)
            if (!string.IsNullOrEmpty(tok) && targetRepo.Contains("/"))
            {
                try
                {
                    string apiJson = HttpGet("https://api.github.com/repos/" + targetRepo + "/contents/tasks/capture_tasks.json", tok);
                    var ser = new JavaScriptSerializer { MaxJsonLength = 32 * 1024 * 1024 };
                    var obj = ser.Deserialize<Dictionary<string, object>>(apiJson);
                    if (obj != null && obj.ContainsKey("content"))
                    {
                        string b64 = Convert.ToString(obj["content"]).Replace("\n", "").Replace("\r", "");
                        string raw = Encoding.UTF8.GetString(Convert.FromBase64String(b64));
                        Log("Synced live checklist from " + targetRepo + " (private).");
                        return ParseTasksJson(raw);
                    }
                }
                catch { }
            }

            // 2. Public default catalog from ajtchess-code/ddo-offline
            try
            {
                string raw = HttpGet("https://raw.githubusercontent.com/" + EngineRepo + "/main/data/capture_tasks.json", null);
                if (!string.IsNullOrEmpty(raw))
                {
                    Log("Synced task catalog from " + EngineRepo + ".");
                    return ParseTasksJson(raw);
                }
            }
            catch { }

            // 3. Local bundled copy
            string local = Path.Combine(GetAppRoot(), "data", "capture_tasks.json");
            if (File.Exists(local))
            {
                Log("Loaded local task catalog: " + local);
                return ParseTasksJson(File.ReadAllText(local, Encoding.UTF8));
            }
            return new List<CaptureTaskItem>();
        }

        private List<CaptureTaskItem> ParseTasksJson(string raw)
        {
            var ser = new JavaScriptSerializer { MaxJsonLength = 32 * 1024 * 1024 };
            var root = ser.Deserialize<Dictionary<string, object>>(raw);
            var list = new List<CaptureTaskItem>();
            if (root == null || !root.ContainsKey("tasks")) return list;
            var arr = root["tasks"] as System.Collections.ArrayList;
            if (arr == null) return list;
            foreach (object itemObj in arr)
            {
                var d = itemObj as Dictionary<string, object>;
                if (d == null) continue;
                var t = new CaptureTaskItem
                {
                    Id = GetStr(d, "id"),
                    Category = GetStr(d, "category"),
                    Title = GetStr(d, "title"),
                    Instructions = GetStr(d, "instructions"),
                    Priority = GetStr(d, "priority", "medium"),
                    Status = GetStr(d, "status", "missing"),
                    Session = GetStr(d, "session"),
                    CompletedAt = GetStr(d, "completed_at")
                };
                if (d.ContainsKey("tags"))
                {
                    var tg = d["tags"] as System.Collections.ArrayList;
                    if (tg != null)
                        foreach (object x in tg) t.Tags.Add(Convert.ToString(x));
                }
                list.Add(t);
            }
            return list;
        }

        private static string GetStr(Dictionary<string, object> d, string key, string defVal = "")
        {
            return d.ContainsKey(key) && d[key] != null ? Convert.ToString(d[key]) : defVal;
        }

        // ------------------------------------------------------------------ UI filtering

        private readonly List<string> categoryKeys = new List<string>();

        private void PopulateCategories()
        {
            string prev = selectedCategory;
            lstCategories.BeginUpdate();
            lstCategories.Items.Clear();
            categoryKeys.Clear();

            int totalMissing = 0;
            var order = new List<string>();
            var missByCat = new Dictionary<string, int>();
            var totByCat = new Dictionary<string, int>();
            foreach (var t in allTasks)
            {
                if (!missByCat.ContainsKey(t.Category))
                {
                    order.Add(t.Category);
                    missByCat[t.Category] = 0;
                    totByCat[t.Category] = 0;
                }
                totByCat[t.Category]++;
                if (t.Status != "done") { missByCat[t.Category]++; totalMissing++; }
            }

            categoryKeys.Add("__ALL__");
            lstCategories.Items.Add("All Categories (" + totalMissing + " missing)");
            foreach (string cat in order)
            {
                categoryKeys.Add(cat);
                lstCategories.Items.Add(cat + " (" + missByCat[cat] + "/" + totByCat[cat] + ")");
            }

            int idx = categoryKeys.IndexOf(prev);
            lstCategories.SelectedIndex = idx >= 0 ? idx : 0;
            lstCategories.EndUpdate();
        }

        private void OnCategorySelected()
        {
            int idx = lstCategories.SelectedIndex;
            selectedCategory = (idx >= 0 && idx < categoryKeys.Count) ? categoryKeys[idx] : "__ALL__";
            ApplyTaskFilter();
        }

        private void ApplyTaskFilter()
        {
            string q = (txtSearch.Text ?? "").Trim().ToLowerInvariant();
            bool onlyMiss = chkMissingOnly.Checked;

            visibleTasks = new List<CaptureTaskItem>();
            lstTasks.BeginUpdate();
            lstTasks.Items.Clear();

            foreach (var t in allTasks)
            {
                if (onlyMiss && t.Status == "done") continue;
                if (selectedCategory != "__ALL__" && t.Category != selectedCategory) continue;
                if (!string.IsNullOrEmpty(q))
                {
                    bool hit = (t.Title.ToLowerInvariant().Contains(q)
                                || t.Category.ToLowerInvariant().Contains(q)
                                || t.Instructions.ToLowerInvariant().Contains(q)
                                || t.Id.ToLowerInvariant().Contains(q));
                    if (!hit) continue;
                }
                visibleTasks.Add(t);
                string mark = t.Status == "done" ? "[DONE] " : (t.Priority == "high" ? "[HIGH] " : "[ ] ");
                lstTasks.Items.Add(mark + t.Title);
            }
            lstTasks.EndUpdate();

            if (visibleTasks.Count > 0)
            {
                lstTasks.SelectedIndex = 0;
            }
            else
            {
                selectedTask = null;
                lblTaskTitle.Text = "No matching tasks";
                lblTaskMeta.Text = "Try clearing the filter or unchecking 'Show missing captures only'.";
                btnStartCap.Enabled = false;
            }
        }

        private void OnTaskSelected()
        {
            int idx = lstTasks.SelectedIndex;
            if (idx < 0 || idx >= visibleTasks.Count) return;
            selectedTask = visibleTasks[idx];
            lblTaskTitle.Text = selectedTask.Title;
            lblTaskMeta.Text = "Category: " + selectedTask.Category
                + "   |   Priority: " + selectedTask.Priority.ToUpperInvariant()
                + "   |   Status: " + selectedTask.Status.ToUpperInvariant();
            txtInstructions.Text = selectedTask.Instructions
                + "\r\n\r\nTip: Log into the official DDO server first, click START CAPTURE, perform this task, then click COMPLETE & UPLOAD.";
            if (!isRecording && !isBusy) btnStartCap.Enabled = true;
        }

        // ------------------------------------------------------------------ Live capture (pktmon / dumpcap)

        private void StartCaptureForSelectedTask()
        {
            if (selectedTask == null || isRecording || isBusy) return;
            if (!IsAdministrator())
            {
                MessageBox.Show("Administrator rights are required for live packet capture.", "DDO Capture Helper", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            Directory.CreateDirectory(rawCapDir);
            string stamp = DateTime.Now.ToString("yyyyMMdd_HHmmss");
            activeEtlPath = Path.Combine(rawCapDir, "live_" + stamp + "_" + selectedTask.Id + ".etl");
            activePcapPath = Path.Combine(rawCapDir, "live_" + stamp + "_" + selectedTask.Id + ".pcapng");
            markers.Clear();
            recordStartUtc = DateTime.UtcNow;

            try
            {
                if (usingPktmon)
                {
                    RunHidden("pktmon.exe", "stop");
                    RunHidden("pktmon.exe", "filter remove");
                    RunHidden("pktmon.exe", "filter add DDO-UDP -t UDP");
                    int rc = RunHidden("pktmon.exe", "start --capture --comp nics --pkt-size 0 --file-name \"" + activeEtlPath + "\"");
                    if (rc != 0) throw new Exception("pktmon start failed (exit code " + rc + ").");
                }
                else
                {
                    string dc = FindDumpcap();
                    if (string.IsNullOrEmpty(dc)) throw new Exception("Neither pktmon nor dumpcap is available.");
                    dumpcapProc = Process.Start(new ProcessStartInfo
                    {
                        FileName = dc,
                        Arguments = "-q -f \"udp portrange 9000-9100 or udp portrange 2900-2910\" -w \"" + activePcapPath + "\"",
                        CreateNoWindow = true,
                        UseShellExecute = false
                    });
                }

                isRecording = true;
                recordTimer.Start();
                btnStartCap.Enabled = false;
                btnStopUpload.Enabled = true;
                btnDropMarker.Enabled = true;
                btnCancelCap.Enabled = true;
                btnRefresh.Enabled = false;
                lstCategories.Enabled = false;
                lstTasks.Enabled = false;
                lblRecStatus.ForeColor = C_ERR;
                lblRecStatus.Text = "● RECORDING 00:00 — Perform task in DDO, then click COMPLETE & UPLOAD!";
                Log("Started capture for [" + selectedTask.Id + "] " + selectedTask.Title);
            }
            catch (Exception ex)
            {
                Log("Failed to start capture: " + ex.Message);
                MessageBox.Show("Could not start packet capture:\n" + ex.Message, "DDO Capture Helper", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private void UpdateRecordingTimer()
        {
            if (!isRecording) return;
            TimeSpan dt = DateTime.UtcNow - recordStartUtc;
            lblRecStatus.Text = string.Format("● RECORDING {0:mm\\:ss}  ({1} markers) — Click COMPLETE & UPLOAD when done", dt, markers.Count);
        }

        private void DropTimestampMarker()
        {
            if (!isRecording) return;
            double sec = (DateTime.UtcNow - recordStartUtc).TotalSeconds;
            string note = (txtMarkerNote.Text ?? "").Trim();
            if (string.IsNullOrEmpty(note)) note = "marker #" + (markers.Count + 1);
            markers.Add(new MarkerEntry { t = Math.Round(sec, 2), text = note });
            txtMarkerNote.Text = "";
            Log(string.Format("Marker at {0:0.0}s: {1}", sec, note));
        }

        private void CancelActiveCapture()
        {
            if (!isRecording) return;
            StopPacketCaptureRaw(convert: false);
            TryDelete(activeEtlPath);
            TryDelete(activePcapPath);
            isRecording = false;
            recordTimer.Stop();
            lstCategories.Enabled = true;
            lstTasks.Enabled = true;
            lblRecStatus.ForeColor = C_MUTED;
            lblRecStatus.Text = "Capture discarded. Ready to record.";
            SetBusy(false);
            Log("Capture discarded.");
        }

        private bool StopPacketCaptureRaw(bool convert)
        {
            if (usingPktmon)
            {
                RunHidden("pktmon.exe", "stop");
                RunHidden("pktmon.exe", "filter remove");
                if (!convert) return false;
                RunHidden("pktmon.exe", "etl2pcap \"" + activeEtlPath + "\" --out \"" + activePcapPath + "\"");
                if (!File.Exists(activePcapPath))
                    RunHidden("pktmon.exe", "pcapng \"" + activeEtlPath + "\" -o \"" + activePcapPath + "\"");
                if (File.Exists(activePcapPath))
                {
                    TryDelete(activeEtlPath);
                    return true;
                }
                return false;
            }
            else
            {
                if (dumpcapProc != null && !dumpcapProc.HasExited)
                {
                    try { dumpcapProc.Kill(); dumpcapProc.WaitForExit(5000); } catch { }
                }
                dumpcapProc = null;
                return convert && File.Exists(activePcapPath);
            }
        }

        private async Task CompleteAndUploadAsync()
        {
            if (!isRecording || selectedTask == null) return;
            var task = selectedTask;
            isRecording = false;
            recordTimer.Stop();
            lstCategories.Enabled = true;
            lstTasks.Enabled = true;

            SetBusy(true, "Stopping capture, decoding Huffman packets & uploading...");
            lblRecStatus.ForeColor = C_GOLD;
            Log("Stopping capture and converting packets...");

            string uploadedUrl = "";
            string savedDir = "";
            string uploadErr = "";

            try
            {
                bool converted = await Task.Run(() => StopPacketCaptureRaw(convert: true));
                if (!converted || !File.Exists(activePcapPath))
                {
                    throw new Exception("Could not convert capture to .pcapng. Raw ETL kept at: " + activeEtlPath);
                }

                string pyExe = GetPythonExe();
                if (string.IsNullOrEmpty(pyExe))
                {
                    await EnsureDependenciesAsync(forceUpdate: false);
                    pyExe = GetPythonExe();
                }
                if (string.IsNullOrEmpty(pyExe))
                    throw new Exception("Portable Python runtime not found. Click 'Update Tools'.");

                string markersPath = Path.Combine(rawCapDir, "markers_" + task.Id + ".json");
                var ser = new JavaScriptSerializer();
                File.WriteAllText(markersPath, ser.Serialize(markers), Encoding.UTF8);

                string workDir = GetAppRoot();
                string args = string.Format(
                    "-m ddo_offline capture --decode \"{0}\" --task \"{1}\" --task-category \"{2}\" --label \"{3}\" --description \"{4}\" --repo \"{5}\" --markers-file \"{6}\" --auto-upload",
                    activePcapPath,
                    task.Id,
                    task.Category.Replace("\"", "'"),
                    task.Id,
                    task.Title.Replace("\"", "'"),
                    targetRepo,
                    markersPath
                );

                Log("Decoding, scrubbing personal info & uploading to " + targetRepo + "...");
                await Task.Run(() =>
                {
                    var psi = new ProcessStartInfo
                    {
                        FileName = pyExe,
                        Arguments = args,
                        WorkingDirectory = workDir,
                        CreateNoWindow = true,
                        UseShellExecute = false,
                        RedirectStandardOutput = true,
                        RedirectStandardError = true
                    };
                    psi.EnvironmentVariables["PYTHONPATH"] = workDir;
                    using (var p = Process.Start(psi))
                    {
                        p.OutputDataReceived += (s, ev) =>
                        {
                            if (string.IsNullOrEmpty(ev.Data)) return;
                            string line = ev.Data;
                            if (line.StartsWith("[CAPTURE_HELPER] UPLOADED "))
                                uploadedUrl = line.Substring("[CAPTURE_HELPER] UPLOADED ".Length).Trim();
                            else if (line.StartsWith("[CAPTURE_HELPER] SAVED "))
                                savedDir = line.Substring("[CAPTURE_HELPER] SAVED ".Length).Trim();
                            else if (line.StartsWith("[CAPTURE_HELPER] UPLOAD_ERROR "))
                                uploadErr = line.Substring("[CAPTURE_HELPER] UPLOAD_ERROR ".Length).Trim();
                            Log(line);
                        };
                        p.ErrorDataReceived += (s, ev) => { if (!string.IsNullOrEmpty(ev.Data)) Log("ERR: " + ev.Data); };
                        p.BeginOutputReadLine();
                        p.BeginErrorReadLine();
                        p.WaitForExit();
                    }
                });

                TryDelete(markersPath);
                TryDelete(activePcapPath);

                if (!string.IsNullOrEmpty(uploadedUrl))
                {
                    task.Status = "done";
                    PopulateCategories();
                    ApplyTaskFilter();
                    lblRecStatus.ForeColor = C_OK;
                    lblRecStatus.Text = "Uploaded successfully! Thank you!";
                    try { Clipboard.SetText(uploadedUrl); } catch { }
                    MessageBox.Show(
                        "Capture decoded, scrubbed, and uploaded!\n\nTask: " + task.Title +
                        "\nLink (copied to clipboard):\n" + uploadedUrl,
                        "Capture Uploaded!",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Information
                    );
                    await RefreshTasksAsync();
                }
                else if (!string.IsNullOrEmpty(savedDir))
                {
                    lblRecStatus.ForeColor = C_WARN;
                    lblRecStatus.Text = "Saved locally (connect GitHub to auto-upload).";
                    string extra = string.IsNullOrEmpty(uploadErr) ? "Click 'GitHub Login' to enable automatic upload." : ("Upload note: " + uploadErr);
                    MessageBox.Show(
                        "Capture was decoded and saved locally:\n" + savedDir + "\n\n" + extra,
                        "Capture Saved Locally",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Warning
                    );
                }
                else
                {
                    lblRecStatus.ForeColor = C_WARN;
                    lblRecStatus.Text = "No DDO packets captured (was the official DDO game running?).";
                }
            }
            catch (Exception ex)
            {
                Log("Error completing capture: " + ex.Message);
                lblRecStatus.ForeColor = C_ERR;
                lblRecStatus.Text = "Capture error (see log).";
                MessageBox.Show("Capture failed:\n" + ex.Message, "DDO Capture Helper", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            finally
            {
                SetBusy(false);
            }
        }

        // ------------------------------------------------------------------ Helpers

        private void LaunchOfficialDdo()
        {
            if (string.IsNullOrEmpty(ddoInstallDir))
                ddoInstallDir = FindDdoInstall();
            string launcher = !string.IsNullOrEmpty(ddoInstallDir) ? Path.Combine(ddoInstallDir, "DNDLauncher.exe") : "";
            if (!File.Exists(launcher))
            {
                using (var ofd = new OpenFileDialog { Title = "Locate DNDLauncher.exe", Filter = "DDO Launcher|DNDLauncher.exe|All Executables|*.exe" })
                {
                    if (ofd.ShowDialog(this) != DialogResult.OK) return;
                    launcher = ofd.FileName;
                    ddoInstallDir = Path.GetDirectoryName(launcher);
                }
            }
            Process.Start(new ProcessStartInfo { FileName = launcher, WorkingDirectory = Path.GetDirectoryName(launcher), UseShellExecute = true });
            Log("Launched official DDO launcher: " + launcher);
        }

        private void InstallSelfAndShortcuts()
        {
            try
            {
                Directory.CreateDirectory(helperRoot);
                string currentExe = Assembly.GetExecutingAssembly().Location;
                string targetExe = Path.Combine(helperRoot, "DDO-Capture-Helper.exe");
                if (!string.Equals(Path.GetFullPath(currentExe), Path.GetFullPath(targetExe), StringComparison.OrdinalIgnoreCase))
                    File.Copy(currentExe, targetExe, true);

                string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                string startMenu = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "DDO Capture Helper");
                Directory.CreateDirectory(startMenu);
                CreateShortcut(Path.Combine(desktop, "DDO Capture Helper.lnk"), targetExe, helperRoot, "Record & upload missing DDO captures (always admin)");
                CreateShortcut(Path.Combine(startMenu, "DDO Capture Helper.lnk"), targetExe, helperRoot, "Record & upload missing DDO captures (always admin)");
                Log("Installed DDO Capture Helper & Desktop/Start Menu shortcuts.");
                MessageBox.Show("Installed shortcut to Desktop and Start Menu!\nLocation: " + targetExe, "DDO Capture Helper", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            catch (Exception ex)
            {
                Log("Shortcut install error: " + ex.Message);
            }
        }

        private static void CreateShortcut(string lnkPath, string targetPath, string workDir, string desc)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            dynamic shell = Activator.CreateInstance(shellType);
            dynamic sc = shell.CreateShortcut(lnkPath);
            sc.TargetPath = targetPath;
            sc.WorkingDirectory = workDir;
            sc.Description = desc;
            sc.IconLocation = targetPath + ",0";
            sc.Save();
        }

        private void LoadSettings()
        {
            try
            {
                if (!File.Exists(settingsFile)) return;
                var ser = new JavaScriptSerializer();
                var obj = ser.Deserialize<Dictionary<string, object>>(File.ReadAllText(settingsFile, Encoding.UTF8));
                if (obj != null && obj.ContainsKey("target_repo"))
                {
                    string r = Convert.ToString(obj["target_repo"]);
                    if (!string.IsNullOrWhiteSpace(r)) targetRepo = r.Trim();
                }
            }
            catch { }
        }

        private void SaveSettings()
        {
            try
            {
                Directory.CreateDirectory(helperRoot);
                var ser = new JavaScriptSerializer();
                File.WriteAllText(settingsFile, ser.Serialize(new Dictionary<string, object> { { "target_repo", targetRepo } }), Encoding.UTF8);
            }
            catch { }
        }

        private static bool IsAdministrator()
        {
            try
            {
                using (WindowsIdentity id = WindowsIdentity.GetCurrent())
                    return new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator);
            }
            catch { return false; }
        }

        private static string FindDumpcap()
        {
            string p = @"C:\Program Files\Wireshark\dumpcap.exe";
            return File.Exists(p) ? p : null;
        }

        private static string FindDdoInstall()
        {
            string[] candidates =
            {
                @"C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online",
                @"C:\Program Files\StandingStoneGames\Dungeons & Dragons Online",
                @"C:\Program Files (x86)\Steam\steamapps\common\Dungeons and Dragons Online",
                @"C:\StandingStoneGames\Dungeons & Dragons Online"
            };
            foreach (string c in candidates)
                if (File.Exists(Path.Combine(c, "DNDLauncher.exe")) || File.Exists(Path.Combine(c, "client_general.dat")))
                    return c;
            return "";
        }

        private static int RunHidden(string fileName, string arguments)
        {
            using (var p = Process.Start(new ProcessStartInfo
            {
                FileName = fileName,
                Arguments = arguments,
                CreateNoWindow = true,
                UseShellExecute = false
            }))
            {
                p.WaitForExit(30000);
                return p.ExitCode;
            }
        }

        private static string HttpGet(string url, string bearerToken)
        {
            var req = (HttpWebRequest)WebRequest.Create(url);
            req.UserAgent = "ddo-capture-helper";
            req.Accept = "application/vnd.github+json";
            req.Timeout = 20000;
            if (!string.IsNullOrEmpty(bearerToken))
                req.Headers["Authorization"] = "Bearer " + bearerToken;
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                return sr.ReadToEnd();
        }

        private static void DownloadFile(string url, string dest)
        {
            using (var wc = new WebClient())
            {
                wc.Headers["User-Agent"] = "ddo-capture-helper";
                wc.DownloadFile(url, dest);
            }
        }

        private static void ExtractZipOverwrite(string zipPath, string destDir)
        {
            using (ZipArchive arch = ZipFile.OpenRead(zipPath))
            {
                foreach (ZipArchiveEntry e in arch.Entries)
                {
                    if (string.IsNullOrEmpty(e.Name)) continue;
                    string outPath = Path.Combine(destDir, e.FullName);
                    Directory.CreateDirectory(Path.GetDirectoryName(outPath));
                    e.ExtractToFile(outPath, true);
                }
            }
        }

        private static void TryDelete(string path)
        {
            try { if (!string.IsNullOrEmpty(path) && File.Exists(path)) File.Delete(path); } catch { }
        }

        [STAThread]
        public static void Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new CaptureHelperForm());
        }
    }
}
