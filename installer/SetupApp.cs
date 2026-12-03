// Dungeons & Dragons Online — Offline Edition Native Windows Setup Wizard (GPL-3.0)
// Pure .NET WinForms installer — zero PowerShell spawning, zero temp script dropping.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("DDO Offline Setup")]
[assembly: AssemblyDescription("Clean-room open-source offline server installer for Dungeons & Dragons Online")]
[assembly: AssemblyCompany("DDO Offline Open-Source Contributors")]
[assembly: AssemblyProduct("Dungeons & Dragons Online - Offline Edition")]
[assembly: AssemblyCopyright("GNU General Public License v3.0 (GPL-3.0-or-later)")]
[assembly: AssemblyVersion("0.2.1.0")]
[assembly: AssemblyFileVersion("0.2.1.0")]

namespace DdoOfflineSetup
{
    internal sealed class SetupForm : Form
    {
        private const string Repo = "ajtchess-code/ddo-offline";
        private const string Branch = "main";
        private const string PythonEmbedUrl = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip";

        private static readonly Color C_BG      = Color.FromArgb(13, 13, 19);
        private static readonly Color C_PANEL   = Color.FromArgb(20, 20, 30);
        private static readonly Color C_SIDE    = Color.FromArgb(16, 14, 22);
        private static readonly Color C_INPUT   = Color.FromArgb(10, 10, 15);
        private static readonly Color C_GOLD    = Color.FromArgb(217, 164, 65);
        private static readonly Color C_GDIM    = Color.FromArgb(138, 104, 42);
        private static readonly Color C_CRIM    = Color.FromArgb(156, 22, 22);
        private static readonly Color C_CRIM_HI = Color.FromArgb(204, 32, 32);
        private static readonly Color C_TEXT    = Color.FromArgb(236, 234, 244);
        private static readonly Color C_MUTED   = Color.FromArgb(168, 162, 184);
        private static readonly Color C_OK      = Color.FromArgb(92, 214, 133);
        private static readonly Color C_WARN    = Color.FromArgb(242, 184, 75);

        private readonly Font fTitle = new Font("Georgia", 15f, FontStyle.Bold);
        private readonly Font fH2    = new Font("Georgia", 12f, FontStyle.Bold);
        private readonly Font fBody  = new Font("Segoe UI", 9.5f, FontStyle.Regular);
        private readonly Font fBold  = new Font("Segoe UI", 9.5f, FontStyle.Bold);
        private readonly Font fSmall = new Font("Segoe UI", 8.5f, FontStyle.Regular);
        private readonly Font fMono  = new Font("Consolas", 8.5f, FontStyle.Regular);

        private readonly List<Panel> pages = new List<Panel>();
        private readonly List<Label> stepLabels = new List<Label>();
        private int currentPage = 0;
        private int progValue = 0;
        private string installedDir;

        private Button btnCancel, btnBack, btnNext;
        private CheckBox chkAccept, chkDesk, chkStart, chkEmbed, chkLaunchNow;
        private TextBox txtInst, txtDdo, txtLog, txtAccount;
        private Label lblDdoStatus, lblProgStatus, lblCompleteBody;
        private Panel progBar;

        public SetupForm()
        {
            ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072; // TLS 1.2
            DoubleBuffered = true;
            Text = "Dungeons & Dragons Online - Offline Edition Setup";
            Size = new Size(780, 540);
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            BackColor = C_BG;
            ForeColor = C_TEXT;

            installedDir = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "DDO-Offline"
            );

            string detectedDdo = FindDdoInstall();
            try
            {
                Icon = Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location);
            }
            catch { }

            BuildBanner();
            BuildSidebar();
            BuildFooter();
            BuildPages(detectedDdo);
            ShowPage(0);
        }

        private static string FindDdoInstall()
        {
            string[] cands = {
                @"C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online",
                @"C:\Program Files\StandingStoneGames\Dungeons & Dragons Online",
                @"C:\Program Files (x86)\Steam\steamapps\common\Dungeons & Dragons Online",
                @"C:\Program Files\Steam\steamapps\common\Dungeons & Dragons Online",
                @"C:\Program Files (x86)\Turbine\DDO Unlimited",
                @"C:\Games\Dungeons & Dragons Online",
                @"D:\SteamLibrary\steamapps\common\Dungeons & Dragons Online",
                @"D:\Games\Dungeons & Dragons Online"
            };
            foreach (string p in cands)
            {
                if (File.Exists(Path.Combine(p, @"x64\dndclient64.exe")) ||
                    File.Exists(Path.Combine(p, "dndclient.exe")))
                    return p;
            }
            return "";
        }

        private Button MakeButton(string text, int x, int y, int w = 116, int h = 34, bool primary = false)
        {
            var b = new Button
            {
                Text = text,
                Location = new Point(x, y),
                Size = new Size(w, h),
                FlatStyle = FlatStyle.Flat,
                Font = fBold,
                Cursor = Cursors.Hand
            };
            if (primary)
            {
                b.BackColor = C_CRIM;
                b.ForeColor = Color.White;
                b.FlatAppearance.BorderColor = C_GOLD;
                b.FlatAppearance.BorderSize = 1;
                b.FlatAppearance.MouseOverBackColor = C_CRIM_HI;
            }
            else
            {
                b.BackColor = Color.FromArgb(32, 30, 44);
                b.ForeColor = C_TEXT;
                b.FlatAppearance.BorderColor = C_GDIM;
                b.FlatAppearance.BorderSize = 1;
                b.FlatAppearance.MouseOverBackColor = Color.FromArgb(46, 43, 62);
            }
            return b;
        }

        private void BuildBanner()
        {
            var banner = new Panel { Location = new Point(0, 0), Size = new Size(780, 74) };
            banner.Paint += (s, e) =>
            {
                var g = e.Graphics;
                g.SmoothingMode = SmoothingMode.AntiAlias;
                var rect = new Rectangle(0, 0, banner.Width, banner.Height);
                using (var br = new LinearGradientBrush(rect, Color.FromArgb(38, 12, 16), Color.FromArgb(14, 14, 22), LinearGradientMode.Horizontal))
                    g.FillRectangle(br, rect);
                using (var penGold = new Pen(C_GOLD, 2f))
                    g.DrawLine(penGold, 0, banner.Height - 2, banner.Width, banner.Height - 2);
                using (var penDim = new Pen(C_GDIM, 1f))
                    g.DrawLine(penDim, 0, banner.Height - 5, banner.Width, banner.Height - 5);

                var pts = new[] {
                    new Point(40, 14), new Point(60, 22), new Point(56, 44),
                    new Point(40, 58), new Point(24, 44), new Point(20, 22)
                };
                using (var brSh = new LinearGradientBrush(new Rectangle(18, 13, 44, 46), C_CRIM_HI, Color.FromArgb(72, 8, 10), 90f))
                    g.FillPolygon(brSh, pts);
                using (var penSh = new Pen(C_GOLD, 1.8f))
                    g.DrawPolygon(penSh, pts);
                using (var fEmb = new Font("Georgia", 13f, FontStyle.Bold))
                    g.DrawString("D", fEmb, Brushes.Gold, 31, 24);
                using (var brGold = new SolidBrush(C_GOLD))
                    g.DrawString("DUNGEONS & DRAGONS OFFLINE", fTitle, brGold, 76, 14);
                using (var brMut = new SolidBrush(C_MUTED))
                    g.DrawString("Open-Source Installer (GPL-3.0)  |  github.com/" + Repo, fSmall, brMut, 78, 43);
            };
            Controls.Add(banner);
        }

        private void BuildSidebar()
        {
            var side = new Panel { Location = new Point(0, 74), Size = new Size(205, 370), BackColor = C_SIDE };
            side.Paint += (s, e) =>
            {
                using (var pen = new Pen(C_GDIM, 1f))
                    e.Graphics.DrawLine(pen, side.Width - 1, 0, side.Width - 1, side.Height);
            };
            string[] names = { "1.  Welcome", "2.  License (GPL-3.0)", "3.  Setup & Folders", "4.  Installing", "5.  Complete" };
            for (int i = 0; i < names.Length; i++)
            {
                var lbl = new Label
                {
                    Text = names[i],
                    Location = new Point(14, 28 + i * 46),
                    Size = new Size(178, 34),
                    TextAlign = ContentAlignment.MiddleLeft,
                    Font = fBold,
                    Padding = new Padding(10, 0, 0, 0)
                };
                side.Controls.Add(lbl);
                stepLabels.Add(lbl);
            }
            side.Controls.Add(new Label
            {
                Text = "Clean-Room Emulator\n127.0.0.1 Local Server\nNever modifies official\nDDO game files.",
                Location = new Point(18, 286),
                Size = new Size(172, 72),
                Font = fSmall,
                ForeColor = C_MUTED
            });
            Controls.Add(side);
        }

        private void BuildFooter()
        {
            var footer = new Panel { Location = new Point(0, 444), Size = new Size(780, 62), BackColor = C_BG };
            footer.Paint += (s, e) =>
            {
                using (var pen = new Pen(C_GDIM, 1f))
                    e.Graphics.DrawLine(pen, 0, 0, footer.Width, 0);
            };
            btnCancel = MakeButton("Cancel", 20, 13, 104);
            btnBack   = MakeButton("< Back", 496, 13, 112);
            btnNext   = MakeButton("Next >", 620, 13, 132, 34, true);

            btnCancel.Click += (s, e) => Close();
            btnBack.Click   += (s, e) => { if (currentPage > 0 && currentPage < 3) ShowPage(currentPage - 1); };
            btnNext.Click   += async (s, e) => await OnNextClicked();

            footer.Controls.AddRange(new Control[] { btnCancel, btnBack, btnNext });
            Controls.Add(footer);
        }

        private void BuildPages(string detectedDdo)
        {
            var host = new Panel { Location = new Point(205, 74), Size = new Size(575, 370), BackColor = C_PANEL };
            Controls.Add(host);

            // Page 0: Welcome
            var p0 = new Panel { Dock = DockStyle.Fill, BackColor = C_PANEL };
            p0.Controls.Add(new Label { Text = "Welcome to DDO Offline Setup", Font = fH2, ForeColor = C_GOLD, Location = new Point(28, 24), Size = new Size(510, 28) });
            p0.Controls.Add(new Label
            {
                Font = fBody, ForeColor = C_TEXT, Location = new Point(28, 64), Size = new Size(516, 270),
                Text =
                    "This wizard will install Dungeons & Dragons Online — Offline Edition on your computer.\r\n\r\n" +
                    "What gets installed:\r\n" +
                    "  •  Local 127.0.0.1 Turbine v2 Game Server & Web Dashboard\r\n" +
                    "  •  Native DDO-styled Offline Launcher & Auto-Patcher\r\n" +
                    "  •  18 playable Stormreach & Korthos zones with 19 live portals\r\n" +
                    "  •  Offline DDO Store (0 DP) with official client artwork\r\n" +
                    "  •  Portable Python 3.12 runtime if Python 3.10+ isn't installed\r\n\r\n" +
                    "Your official Dungeons & Dragons Online installation is NEVER modified.\r\n\r\n" +
                    "Click Next to review the GPL-3.0 open-source license."
            });
            pages.Add(p0);

            // Page 1: License
            var p1 = new Panel { Dock = DockStyle.Fill, BackColor = C_PANEL, Visible = false };
            p1.Controls.Add(new Label { Text = "GNU General Public License v3.0 (Open Source)", Font = fH2, ForeColor = C_GOLD, Location = new Point(28, 20), Size = new Size(510, 26) });
            p1.Controls.Add(new TextBox
            {
                Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical,
                BackColor = C_INPUT, ForeColor = C_TEXT, Font = fMono, BorderStyle = BorderStyle.FixedSingle,
                Location = new Point(28, 56), Size = new Size(516, 244),
                Text =
                    "DDO Offline — Clean-Room Local Server Emulator for Dungeons & Dragons Online\r\n" +
                    "Licensed under the GNU General Public License v3.0 (GPL-3.0-or-later)\r\n" +
                    "Source Repository: https://github.com/" + Repo + "\r\n\r\n" +
                    "This program is free software: you can redistribute it and/or modify it under the\r\n" +
                    "terms of the GNU General Public License as published by the Free Software Foundation,\r\n" +
                    "either version 3 of the License, or (at your option) any later version.\r\n\r\n" +
                    "This program is distributed in the hope that it will be useful, but WITHOUT ANY\r\n" +
                    "WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A\r\n" +
                    "PARTICULAR PURPOSE. See the full LICENSE file in the repository for details.\r\n\r\n" +
                    "Clean-Room Notice:\r\n" +
                    "- Requires your own legally installed copy of Dungeons & Dragons Online.\r\n" +
                    "- Never modifies, patches, or redistributes proprietary game binaries or .dat assets."
            });
            chkAccept = new CheckBox
            {
                Text = "I accept the terms of the GNU General Public License v3.0",
                Font = fBold, ForeColor = C_GOLD, Location = new Point(28, 314), Size = new Size(490, 28)
            };
            chkAccept.CheckedChanged += (s, e) => { if (currentPage == 1) btnNext.Enabled = chkAccept.Checked; };
            p1.Controls.Add(chkAccept);
            pages.Add(p1);

            // Page 2: Folders
            var p2 = new Panel { Dock = DockStyle.Fill, BackColor = C_PANEL, Visible = false };
            p2.Controls.Add(new Label { Text = "Installation & DDO Client Folder", Font = fH2, ForeColor = C_GOLD, Location = new Point(28, 20), Size = new Size(510, 26) });
            p2.Controls.Add(new Label { Text = "Install DDO Offline to (no Admin rights required):", Font = fBold, ForeColor = C_TEXT, Location = new Point(28, 58), Size = new Size(440, 20) });
            txtInst = new TextBox { Text = installedDir, BackColor = C_INPUT, ForeColor = C_TEXT, Font = fBody, BorderStyle = BorderStyle.FixedSingle, Location = new Point(28, 82), Size = new Size(420, 26) };
            var btnBrInst = MakeButton("Browse...", 456, 80, 88, 28);
            btnBrInst.Click += (s, e) =>
            {
                using (var fbd = new FolderBrowserDialog { SelectedPath = txtInst.Text })
                    if (fbd.ShowDialog() == DialogResult.OK) txtInst.Text = fbd.SelectedPath;
            };

            p2.Controls.Add(new Label { Text = "Your existing Dungeons & Dragons Online folder:", Font = fBold, ForeColor = C_TEXT, Location = new Point(28, 126), Size = new Size(440, 20) });
            txtDdo = new TextBox { Text = detectedDdo, BackColor = C_INPUT, ForeColor = C_TEXT, Font = fBody, BorderStyle = BorderStyle.FixedSingle, Location = new Point(28, 150), Size = new Size(420, 26) };
            var btnBrDdo = MakeButton("Browse...", 456, 148, 88, 28);
            btnBrDdo.Click += (s, e) =>
            {
                using (var fbd = new FolderBrowserDialog())
                {
                    if (!string.IsNullOrWhiteSpace(txtDdo.Text) && Directory.Exists(txtDdo.Text)) fbd.SelectedPath = txtDdo.Text;
                    if (fbd.ShowDialog() == DialogResult.OK) txtDdo.Text = fbd.SelectedPath;
                }
            };

            lblDdoStatus = new Label { Location = new Point(28, 180), Size = new Size(510, 20), Font = fSmall };
            Action refreshDdoStatus = () =>
            {
                string p = txtDdo.Text.Trim();
                if (!string.IsNullOrEmpty(p) && (File.Exists(Path.Combine(p, @"x64\dndclient64.exe")) || File.Exists(Path.Combine(p, "dndclient.exe"))))
                {
                    lblDdoStatus.Text = "Verified: Found Dungeons & Dragons Online client executable.";
                    lblDdoStatus.ForeColor = C_OK;
                }
                else
                {
                    lblDdoStatus.Text = "Optional now: You can also set your DDO folder later in config.json.";
                    lblDdoStatus.ForeColor = C_WARN;
                }
            };
            txtDdo.TextChanged += (s, e) => refreshDdoStatus();
            refreshDdoStatus();

            chkDesk  = new CheckBox { Text = "Create Desktop shortcut ('Play DDO Offline')", Checked = true, Font = fBody, ForeColor = C_TEXT, Location = new Point(28, 222), Size = new Size(460, 24) };
            chkStart = new CheckBox { Text = "Create Start Menu shortcuts (Play, Update, Uninstall)", Checked = true, Font = fBody, ForeColor = C_TEXT, Location = new Point(28, 252), Size = new Size(460, 24) };
            chkEmbed = new CheckBox { Text = "Automatically download portable Python 3.12 if Python 3.10+ is missing", Checked = true, Font = fBody, ForeColor = C_TEXT, Location = new Point(28, 282), Size = new Size(500, 24) };

            // Co-Op account name: how other players find and add you (claimed on the DDO Offline Discord service).
            p2.Controls.Add(new Label { Text = "Account name (other players add you to Co-Op by this):", Font = fBold, ForeColor = C_TEXT, Location = new Point(28, 316), Size = new Size(330, 20) });
            txtAccount = new TextBox { Text = SuggestAccountName(), MaxLength = 20, BackColor = C_INPUT, ForeColor = C_TEXT, Font = fBody, BorderStyle = BorderStyle.FixedSingle, Location = new Point(362, 313), Size = new Size(182, 26) };

            p2.Controls.AddRange(new Control[] { txtInst, btnBrInst, txtDdo, btnBrDdo, lblDdoStatus, chkDesk, chkStart, chkEmbed, txtAccount });
            pages.Add(p2);

            // Page 3: Installing
            var p3 = new Panel { Dock = DockStyle.Fill, BackColor = C_PANEL, Visible = false };
            p3.Controls.Add(new Label { Text = "Installing Dungeons & Dragons Online — Offline Edition", Font = fH2, ForeColor = C_GOLD, Location = new Point(28, 22), Size = new Size(520, 26) });
            lblProgStatus = new Label { Text = "Preparing installation...", Font = fBold, ForeColor = C_TEXT, Location = new Point(28, 60), Size = new Size(516, 22) };
            progBar = new Panel { Location = new Point(28, 88), Size = new Size(516, 26), BackColor = C_INPUT };
            progBar.Paint += (s, e) =>
            {
                var g = e.Graphics;
                int w = (int)((progBar.Width - 4) * (progValue / 100.0));
                if (w > 0)
                {
                    var r = new Rectangle(2, 2, w, progBar.Height - 4);
                    using (var br = new LinearGradientBrush(r, Color.FromArgb(46, 206, 86), Color.FromArgb(24, 146, 52), 90f))
                        g.FillRectangle(br, r);
                }
                using (var pen = new Pen(C_GOLD, 1.5f))
                    g.DrawRectangle(pen, 0, 0, progBar.Width - 1, progBar.Height - 1);
                string t = progValue + "%";
                var sz = g.MeasureString(t, fBold);
                g.DrawString(t, fBold, Brushes.White, (progBar.Width - sz.Width) / 2f, (progBar.Height - sz.Height) / 2f);
            };
            txtLog = new TextBox
            {
                Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical,
                BackColor = C_INPUT, ForeColor = C_MUTED, Font = fMono, BorderStyle = BorderStyle.FixedSingle,
                Location = new Point(28, 126), Size = new Size(516, 214)
            };
            p3.Controls.AddRange(new Control[] { lblProgStatus, progBar, txtLog });
            pages.Add(p3);

            // Page 4: Complete
            var p4 = new Panel { Dock = DockStyle.Fill, BackColor = C_PANEL, Visible = false };
            p4.Controls.Add(new Label { Text = "Installation Complete!", Font = fH2, ForeColor = C_GOLD, Location = new Point(28, 24), Size = new Size(510, 28) });
            lblCompleteBody = new Label { Font = fBody, ForeColor = C_TEXT, Location = new Point(28, 66), Size = new Size(516, 184) };
            chkLaunchNow = new CheckBox { Text = "Launch DDO Offline now", Checked = true, Font = fBold, ForeColor = C_GOLD, Location = new Point(28, 268), Size = new Size(340, 28) };
            p4.Controls.AddRange(new Control[] { lblCompleteBody, chkLaunchNow });
            pages.Add(p4);

            foreach (var p in pages) host.Controls.Add(p);
        }

        private static readonly Regex AccountNameRe = new Regex("^[A-Za-z][A-Za-z0-9_-]{2,19}$");

        private static string SuggestAccountName()
        {
            string n = Regex.Replace(Environment.UserName ?? "", "[^A-Za-z0-9_-]", "");
            if (n.Length > 0 && !char.IsLetter(n[0])) n = "Hero" + n;
            if (n.Length > 20) n = n.Substring(0, 20);
            return AccountNameRe.IsMatch(n) ? n : "Adventurer" + new Random().Next(100, 999);
        }

        private void ShowPage(int idx)
        {
            currentPage = idx;
            for (int i = 0; i < pages.Count; i++)
            {
                pages[i].Visible = (i == idx);
                if (i == idx)
                {
                    stepLabels[i].BackColor = Color.FromArgb(72, 16, 18);
                    stepLabels[i].ForeColor = C_GOLD;
                }
                else if (i < idx)
                {
                    stepLabels[i].BackColor = C_SIDE;
                    stepLabels[i].ForeColor = C_OK;
                }
                else
                {
                    stepLabels[i].BackColor = C_SIDE;
                    stepLabels[i].ForeColor = C_MUTED;
                }
            }
            btnBack.Enabled = (idx == 1 || idx == 2);
            btnCancel.Enabled = (idx < 3);
            if (idx == 0) { btnNext.Text = "Next >"; btnNext.Enabled = true; }
            else if (idx == 1) { btnNext.Text = "Next >"; btnNext.Enabled = chkAccept.Checked; }
            else if (idx == 2) { btnNext.Text = "Install"; btnNext.Enabled = true; }
            else if (idx == 3) { btnNext.Text = "Installing..."; btnNext.Enabled = false; }
            else if (idx == 4) { btnNext.Text = "Finish"; btnNext.Enabled = true; btnCancel.Visible = false; btnBack.Visible = false; }
        }

        private void ReportProgress(int pct, string msg)
        {
            if (InvokeRequired) { Invoke(new Action(() => ReportProgress(pct, msg))); return; }
            progValue = pct;
            lblProgStatus.Text = msg;
            txtLog.AppendText("[" + pct + "%] " + msg + "\r\n");
            progBar.Invalidate();
        }

        private async Task OnNextClicked()
        {
            if (currentPage < 2) { ShowPage(currentPage + 1); return; }
            if (currentPage == 2)
            {
                string accountName = txtAccount.Text.Trim();
                if (!AccountNameRe.IsMatch(accountName))
                {
                    MessageBox.Show("Choose an account name of 3-20 letters, numbers, _ or -, starting with a letter.\n\nOther players add you to their Co-Op sessions by this name.",
                        "DDO Offline Setup", MessageBoxButtons.OK, MessageBoxIcon.Information);
                    txtAccount.Focus();
                    return;
                }
                installedDir = ResolveInstallDir(txtInst.Text.Trim(), txtDdo.Text.Trim());
                if (installedDir == null) return;
                txtInst.Text = installedDir;
                string ddoPath = txtDdo.Text.Trim();
                bool desk = chkDesk.Checked;
                bool start = chkStart.Checked;
                bool embed = chkEmbed.Checked;
                ShowPage(3);
                txtLog.Clear();
                try
                {
                    string ver = await Task.Run(() => RunInstall(installedDir, ddoPath, desk, start, embed, accountName));
                    lblCompleteBody.Text =
                        "Dungeons & Dragons Online — Offline Edition (v" + ver + ") has been installed!\r\n\r\n" +
                        "  Install Folder : " + installedDir + "\r\n" +
                        "  Auto-Updater   : Enabled (tracks github.com/" + Repo + ")\r\n" +
                        "  Zones Ready    : 18 Stormreach & Korthos zones + 19 live portals\r\n\r\n" +
                        "Every time you open 'Play DDO Offline', the native launcher checks GitHub for updates and keeps your saved characters safe.";
                    ShowPage(4);
                }
                catch (Exception ex)
                {
                    ReportProgress(progValue, "ERROR: " + ex.Message);
                    MessageBox.Show("Installation failed:\n" + ex.Message, "DDO Offline Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    ShowPage(2);
                }
                return;
            }
            if (currentPage == 4)
            {
                if (chkLaunchNow.Checked)
                {
                    string launcherExe = Path.Combine(installedDir, "DDO-Offline-Launcher.exe");
                    if (!File.Exists(launcherExe)) launcherExe = Path.Combine(installedDir, @"installer\Play-DDO-Offline.cmd");
                    if (File.Exists(launcherExe))
                    {
                        Process.Start(new ProcessStartInfo
                        {
                            FileName = launcherExe,
                            WorkingDirectory = installedDir,
                            UseShellExecute = true
                        });
                    }
                }
                Close();
            }
        }

        /// <summary>
        /// Never install straight into a folder that holds other things (e.g. D:\Games) or into the
        /// DDO client folder: a `DDO-Offline` subfolder is used instead, so updates and the uninstaller
        /// only ever touch DDO Offline's own files.
        /// </summary>
        private string ResolveInstallDir(string chosen, string ddoPath)
        {
            if (string.IsNullOrEmpty(chosen))
            {
                MessageBox.Show("Please choose an install folder.", "DDO Offline Setup", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return null;
            }
            string full;
            try { full = Path.GetFullPath(chosen).TrimEnd('\\'); }
            catch (Exception ex)
            {
                MessageBox.Show("That install folder isn't valid:\n" + ex.Message, "DDO Offline Setup", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return null;
            }
            bool isDdoClientDir = File.Exists(Path.Combine(full, "dndclient.exe")) ||
                                  File.Exists(Path.Combine(full, @"x64\dndclient64.exe")) ||
                                  (!string.IsNullOrEmpty(ddoPath) && string.Equals(full, SafeFullPath(ddoPath), StringComparison.OrdinalIgnoreCase));
            bool isExistingInstall = File.Exists(Path.Combine(full, @"ddo_offline\__init__.py"));
            bool isDriveRoot = Path.GetPathRoot(full).TrimEnd('\\').Equals(full, StringComparison.OrdinalIgnoreCase);
            bool hasOtherFiles = Directory.Exists(full) && Directory.EnumerateFileSystemEntries(full).GetEnumerator().MoveNext();
            if (!isExistingInstall && (isDdoClientDir || isDriveRoot || hasOtherFiles))
                full = Path.Combine(full, "DDO-Offline");
            return full;
        }

        private static string SafeFullPath(string p)
        {
            try { return Path.GetFullPath(p).TrimEnd('\\'); } catch { return p; }
        }

        private static string FindSystemPython()
        {
            string[] names = { "python.exe", "python3.exe" };
            string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string dir in pathEnv.Split(';'))
            {
                if (string.IsNullOrWhiteSpace(dir)) continue;
                string low = dir.ToLowerInvariant();
                if (low.Contains("windowsapps")) continue;
                foreach (string nm in names)
                {
                    string cand = Path.Combine(dir.Trim(), nm);
                    if (!File.Exists(cand)) continue;
                    try
                    {
                        var psi = new ProcessStartInfo
                        {
                            FileName = cand,
                            Arguments = "-c \"import sys; print(sys.version_info[0], sys.version_info[1])\"",
                            RedirectStandardOutput = true,
                            UseShellExecute = false,
                            CreateNoWindow = true
                        };
                        using (var p = Process.Start(psi))
                        {
                            string outStr = p.StandardOutput.ReadToEnd().Trim();
                            p.WaitForExit(3000);
                            string[] parts = outStr.Split(' ');
                            if (parts.Length >= 2 && int.Parse(parts[0]) == 3 && int.Parse(parts[1]) >= 10)
                                return cand;
                        }
                    }
                    catch { }
                }
            }
            return "";
        }

        private static string JsonEscape(string s)
        {
            return (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"");
        }

        private static void CreateShortcut(string lnkPath, string target, string args, string workDir, string iconPath, string desc, int winStyle = 1)
        {
            Type t = Type.GetTypeFromProgID("WScript.Shell");
            dynamic shell = Activator.CreateInstance(t);
            dynamic sc = shell.CreateShortcut(lnkPath);
            sc.TargetPath = target;
            if (!string.IsNullOrEmpty(args)) sc.Arguments = args;
            if (!string.IsNullOrEmpty(workDir)) sc.WorkingDirectory = workDir;
            if (!string.IsNullOrEmpty(iconPath) && File.Exists(iconPath)) sc.IconLocation = iconPath + ",0";
            if (!string.IsNullOrEmpty(desc)) sc.Description = desc;
            sc.WindowStyle = winStyle;
            sc.Save();
        }

        private static bool CompileLauncherExe(string targetDir, string iconPath)
        {
            string csPath = Path.Combine(targetDir, @"installer\LauncherApp.cs");
            if (!File.Exists(csPath)) return false;
            string winDir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            string csc = Path.Combine(winDir, @"Microsoft.NET\Framework64\v4.0.30319\csc.exe");
            if (!File.Exists(csc)) csc = Path.Combine(winDir, @"Microsoft.NET\Framework\v4.0.30319\csc.exe");
            if (!File.Exists(csc)) return false;
            string outExe = Path.Combine(targetDir, "DDO-Offline-Launcher.exe");
            string icoArg = (!string.IsNullOrEmpty(iconPath) && iconPath.EndsWith(".ico", StringComparison.OrdinalIgnoreCase) && File.Exists(iconPath))
                ? " /win32icon:\"" + iconPath + "\""
                : "";
            var psi = new ProcessStartInfo
            {
                FileName = csc,
                Arguments = "/nologo /target:winexe /optimize+ /out:\"" + outExe + "\"" + icoArg +
                            " /reference:System.Windows.Forms.dll /reference:System.Drawing.dll \"" + csPath + "\"",
                WorkingDirectory = targetDir,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            using (var p = Process.Start(psi))
            {
                if (!p.WaitForExit(60000))
                {
                    try { p.Kill(); } catch { }
                    return false;
                }
                return p.ExitCode == 0 && File.Exists(outExe);
            }
        }

        private static WebClient NewClient()
        {
            var wc = new WebClient();
            wc.Headers.Add("User-Agent", "ddo-offline-setup/0.2.1");
            wc.Headers.Add("Accept", "*/*");
            return wc;
        }

        private string RunInstall(string targetDir, string ddoPath, bool createDesk, bool createStart, bool allowEmbed, string accountName)
        {
            ReportProgress(5, "Preparing installation directory: " + targetDir);
            Directory.CreateDirectory(targetDir);
            Directory.CreateDirectory(Path.Combine(targetDir, "data"));

            string pyExe = FindSystemPython();
            string embedPy = Path.Combine(targetDir, @"runtime\python.exe");
            if (string.IsNullOrEmpty(pyExe) && File.Exists(embedPy)) pyExe = embedPy;
            string remoteSha = "";

            if (string.IsNullOrEmpty(pyExe))
            {
                if (!allowEmbed) throw new InvalidOperationException("Python 3.10+ not found and portable runtime download is disabled.");
                ReportProgress(15, "Downloading portable Python 3.12 runtime (~10 MB)...");
                string pyZip = Path.Combine(Path.GetTempPath(), "ddo_offline_py312.zip");
                using (var wc = NewClient()) wc.DownloadFile(PythonEmbedUrl, pyZip);
                ReportProgress(28, "Extracting portable Python 3.12 runtime...");
                string rtDir = Path.Combine(targetDir, "runtime");
                if (Directory.Exists(rtDir)) Directory.Delete(rtDir, true);
                ZipFile.ExtractToDirectory(pyZip, rtDir);
                try { File.Delete(pyZip); } catch { }
                foreach (string pth in Directory.GetFiles(rtDir, "python*._pth"))
                {
                    var lines = new List<string> { ".." };
                    lines.AddRange(File.ReadAllLines(pth));
                    lines.Add("import site");
                    File.WriteAllLines(pth, lines.ToArray(), Encoding.ASCII);
                    break;
                }
                pyExe = embedPy;
                ReportProgress(35, "Portable Python ready: " + pyExe);
            }
            else
            {
                ReportProgress(30, "Using Python runtime: " + pyExe);
            }

            // Optional commit SHA lookup (non-fatal if GitHub API is rate-limited)
            try
            {
                ReportProgress(40, "Checking latest build on GitHub (" + Repo + ")...");
                using (var wc = NewClient())
                {
                    wc.Headers["Accept"] = "application/vnd.github+json";
                    string json = wc.DownloadString("https://api.github.com/repos/" + Repo + "/commits/" + Branch);
                    var m = Regex.Match(json, "\"sha\"\\s*:\\s*\"([0-9a-f]{40})\"");
                    if (m.Success)
                    {
                        remoteSha = m.Groups[1].Value;
                        ReportProgress(46, "Latest commit: " + remoteSha.Substring(0, 7));
                    }
                }
            }
            catch
            {
                ReportProgress(46, "Downloading directly from GitHub archive...");
            }

            // Always download from github.com/archive (no API rate limit and never 403s!)
            string zipUrl = !string.IsNullOrEmpty(remoteSha)
                ? "https://github.com/" + Repo + "/archive/" + remoteSha + ".zip"
                : "https://github.com/" + Repo + "/archive/refs/heads/" + Branch + ".zip";

            string srcZip = Path.Combine(Path.GetTempPath(), "ddo_offline_src_" + Guid.NewGuid().ToString("N") + ".zip");
            ReportProgress(52, "Downloading DDO Offline from GitHub...");
            using (var wc = NewClient()) wc.DownloadFile(zipUrl, srcZip);

            ReportProgress(66, "Extracting files (preserving any existing saves & config)...");
            string stage = Path.Combine(Path.GetTempPath(), "ddo_offline_stage_" + Guid.NewGuid().ToString("N"));
            ZipFile.ExtractToDirectory(srcZip, stage);
            try { File.Delete(srcZip); } catch { }

            string[] topDirs = Directory.GetDirectories(stage);
            string srcRoot = (topDirs.Length == 1 && Directory.Exists(Path.Combine(topDirs[0], "ddo_offline"))) ? topDirs[0] : stage;

            var protectedRel = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
            {
                "config.json", @"data\ddo_offline.db", @"data\ddo_offline.db-wal", @"data\ddo_offline.db-shm", @"data\install_meta.json"
            };
            foreach (string srcFile in Directory.GetFiles(srcRoot, "*", SearchOption.AllDirectories))
            {
                string rel = srcFile.Substring(srcRoot.Length).TrimStart('\\');
                if (protectedRel.Contains(rel)) continue;
                if (rel.IndexOf("__pycache__", StringComparison.OrdinalIgnoreCase) >= 0) continue;
                string dstFile = Path.Combine(targetDir, rel);
                Directory.CreateDirectory(Path.GetDirectoryName(dstFile));
                File.Copy(srcFile, dstFile, true);
            }
            try { Directory.Delete(stage, true); } catch { }

            // Write config.json if missing (or update ddo_install_dir if user chose one)
            ReportProgress(76, "Writing local configuration...");
            string cfgPath = Path.Combine(targetDir, "config.json");
            if (!File.Exists(cfgPath))
            {
                string cfgJson = "{\n" +
                    "  \"ddo_install_dir\": \"" + JsonEscape(ddoPath) + "\",\n" +
                    "  \"ddobuilder_data_dir\": \"\",\n" +
                    "  \"world_name\": \"Offline Eberron\",\n" +
                    "  \"account_name\": \"" + JsonEscape(accountName) + "\",\n" +
                    "  \"subscription_name\": \"DDO_OFFLINE_SUB\",\n" +
                    "  \"language\": \"EN\",\n" +
                    "  \"bind_host\": \"127.0.0.1\",\n" +
                    "  \"gls_http_port\": 8080,\n" +
                    "  \"world_udp_port\": 9000,\n" +
                    "  \"zone_udp_port\": 9001,\n" +
                    "  \"chat_udp_port\": 2900,\n" +
                    "  \"database_path\": \"data/ddo_offline.db\",\n" +
                    "  \"capture_dir\": \"captures\",\n" +
                    "  \"community_url\": \"https://discord.gg/ddo-offline\",\n" +
                    "  \"support_url\": \"https://discord.com/channels/1577710697092092164/1578105367806615634\",\n" +
                    "  \"community_api_url\": \"\",\n" +
                    "  \"coop_http_port\": 9010\n" +
                    "}\n";
                File.WriteAllText(cfgPath, cfgJson, new UTF8Encoding(false));
            }
            else
            {
                // Reinstall/upgrade: keep every setting, only take the account name chosen in this wizard.
                string raw = File.ReadAllText(cfgPath, Encoding.UTF8);
                string updated = Regex.Replace(raw, "\"account_name\"\\s*:\\s*\"[^\"]*\"",
                    "\"account_name\": \"" + JsonEscape(accountName) + "\"");
                if (updated != raw) File.WriteAllText(cfgPath, updated, new UTF8Encoding(false));
            }

            string version = "0.2.1";
            string initPy = Path.Combine(targetDir, @"ddo_offline\__init__.py");
            if (File.Exists(initPy))
            {
                var vm = Regex.Match(File.ReadAllText(initPy), "__version__\\s*=\\s*\"([^\"]+)\"");
                if (vm.Success) version = vm.Groups[1].Value;
            }

            string metaJson = "{\n" +
                "  \"repo\": \"" + Repo + "\",\n" +
                "  \"branch\": \"" + Branch + "\",\n" +
                "  \"channel\": \"main\",\n" +
                "  \"version\": \"" + JsonEscape(version) + "\",\n" +
                "  \"commit_sha\": \"" + JsonEscape(remoteSha) + "\",\n" +
                "  \"python_exe\": \"" + JsonEscape(pyExe) + "\",\n" +
                "  \"updated_at\": \"" + DateTime.UtcNow.ToString("o") + "\"\n" +
                "}\n";
            File.WriteAllText(Path.Combine(targetDir, @"data\install_meta.json"), metaJson, new UTF8Encoding(false));

            // Seed 18 zones + 19 portals into SQLite
            ReportProgress(84, "Seeding 18 Stormreach & Korthos zones into SQLite...");
            var seedPsi = new ProcessStartInfo
            {
                FileName = pyExe,
                Arguments = "-c \"from ddo_offline.zone_importer import seed_zone_catalog_if_empty; seed_zone_catalog_if_empty(force=True)\"",
                WorkingDirectory = targetDir,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            using (var sp = Process.Start(seedPsi)) sp.WaitForExit(15000);

            // Compile native C# DDO-Offline-Launcher.exe (zero PowerShell!)
            ReportProgress(90, "Building native DDO Offline Launcher...");
            string customIco = Path.Combine(targetDir, @"installer\ddo_offline.ico");
            bool launcherBuilt = CompileLauncherExe(targetDir, customIco);
            if (!launcherBuilt)
                ReportProgress(91, "Could not build the native launcher (.NET Framework 4 compiler missing?); using the PowerShell launcher instead.");

            // Shortcuts & Add/Remove Programs
            ReportProgress(94, "Creating Desktop & Start Menu shortcuts...");
            string iconPath = "";
            if (!string.IsNullOrEmpty(ddoPath))
            {
                foreach (string c in new[] { "dndlauncher.exe", @"x64\dndclient64.exe", "dndclient.exe" })
                {
                    string cp = Path.Combine(ddoPath, c);
                    if (File.Exists(cp)) { iconPath = cp; break; }
                }
            }
            if (string.IsNullOrEmpty(iconPath) && File.Exists(customIco)) iconPath = customIco;

            string psExe = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), @"WindowsPowerShell\v1.0\powershell.exe");
            // Shortcuts point at the native launcher, or the PowerShell launcher if it couldn't be built
            // (before, they pointed at an exe that didn't exist).
            string launcherExe = launcherBuilt
                ? Path.Combine(targetDir, "DDO-Offline-Launcher.exe")
                : Path.Combine(targetDir, @"installer\Play-DDO-Offline.cmd");
            string uninstPs1 = Path.Combine(targetDir, @"installer\Uninstall-DDO-Offline.ps1");
            string uninstArgs = "-NoProfile -ExecutionPolicy Bypass -File \"" + uninstPs1 + "\"";

            if (createDesk)
            {
                string desk = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                CreateShortcut(Path.Combine(desk, "Play DDO Offline.lnk"), launcherExe, "", targetDir, iconPath, "Launch DDO Offline");
            }
            if (createStart)
            {
                string sm = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "DDO Offline");
                Directory.CreateDirectory(sm);
                CreateShortcut(Path.Combine(sm, "Play DDO Offline.lnk"), launcherExe, "", targetDir, iconPath, "Launch DDO Offline");
                CreateShortcut(Path.Combine(sm, "Update DDO Offline.lnk"), Path.Combine(targetDir, @"installer\Update-DDO-Offline.cmd"), "", targetDir, iconPath, "Update DDO Offline");
                CreateShortcut(Path.Combine(sm, "Record DDO Capture.lnk"), Path.Combine(targetDir, @"installer\Capture-DDO-Offline.cmd"), "", targetDir, iconPath, "Record a DDO session and upload it for review");
                CreateShortcut(Path.Combine(sm, "Uninstall DDO Offline.lnk"), psExe, uninstArgs, targetDir, iconPath, "Uninstall DDO Offline", 7);
            }

            using (var rk = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\DDOOffline"))
            {
                rk.SetValue("DisplayName", "Dungeons & Dragons Online - Offline Edition");
                rk.SetValue("DisplayVersion", version);
                rk.SetValue("Publisher", "DDO Offline Open-Source Contributors (GPL-3.0)");
                rk.SetValue("InstallLocation", targetDir);
                rk.SetValue("UninstallString", "\"" + psExe + "\" " + uninstArgs);
                rk.SetValue("URLInfoAbout", "https://github.com/" + Repo);
                if (!string.IsNullOrEmpty(iconPath)) rk.SetValue("DisplayIcon", iconPath);
            }

            ReportProgress(100, "Installation complete! DDO Offline v" + version + " is ready.");
            return version;
        }
    }

    internal static class Program
    {
        [STAThread]
        private static void Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new SetupForm());
        }
    }
}
