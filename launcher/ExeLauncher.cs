using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Amazon Music 360RA Downloader")]
[assembly: AssemblyDescription("WinUI 3 launcher using a locally installed Python. Python is not bundled.")]
[assembly: AssemblyVersion("1.0.0.0")]

internal static class Launcher
{
    internal static readonly string State = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "AmazonMusicWinUI");

    internal static string Quote(string value)
    {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in value)
        {
            if (c == '\\') { slashes++; continue; }
            if (c == '"') result.Append('\\', slashes * 2 + 1).Append('"');
            else result.Append('\\', slashes).Append(c);
            slashes = 0;
        }
        return result.Append('\\', slashes * 2).Append('"').ToString();
    }

    internal static ProcessStartInfo StartInfo(string file, string arguments)
    {
        var info = new ProcessStartInfo(file, arguments);
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.RedirectStandardOutput = true;
        info.RedirectStandardError = true;
        info.StandardOutputEncoding = Encoding.UTF8;
        info.StandardErrorEncoding = Encoding.UTF8;
        info.EnvironmentVariables["PYTHONUTF8"] = "1";
        info.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";
        return info;
    }

    private static string FindOnPath(string name)
    {
        foreach (string item in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
        {
            try
            {
                if (item.IndexOf("WindowsApps", StringComparison.OrdinalIgnoreCase) >= 0) continue;
                string path = Path.Combine(item.Trim().Trim('"'), name);
                if (File.Exists(path)) return path;
            }
            catch { }
        }
        return null;
    }

    private static string Probe(string executable, string prefix)
    {
        if (String.IsNullOrEmpty(executable) || !File.Exists(executable)) return null;
        try
        {
            const string code = "import sys,struct;print(sys.executable);sys.exit(0 if (3,10)<=sys.version_info[:2]<=(3,13) and struct.calcsize('P')==8 else 1)";
            using (var process = Process.Start(StartInfo(executable, prefix + " -c " + Quote(code))))
            {
                if (!process.WaitForExit(10000)) { process.Kill(); return null; }
                string output = process.StandardOutput.ReadToEnd().Trim();
                if (process.ExitCode == 0 && File.Exists(output)) return output;
            }
        }
        catch { }
        return null;
    }

    internal static string FindPython()
    {
        var launchers = new List<string>();
        launchers.Add(FindOnPath("py.exe"));
        launchers.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "py.exe"));
        launchers.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "Python", "Launcher", "py.exe"));
        foreach (string launcher in launchers)
        {
            foreach (string version in new[] { "-3.12", "-3.13", "-3.11", "-3.10" })
            {
                string result = Probe(launcher, version);
                if (result != null) return result;
            }
        }
        foreach (RegistryHive hive in new[] { RegistryHive.CurrentUser, RegistryHive.LocalMachine })
        foreach (RegistryView view in new[] { RegistryView.Registry64, RegistryView.Registry32 })
        {
            try
            {
                using (RegistryKey root = RegistryKey.OpenBaseKey(hive, view))
                using (RegistryKey core = root.OpenSubKey(@"SOFTWARE\Python\PythonCore"))
                {
                    if (core == null) continue;
                    foreach (string version in core.GetSubKeyNames())
                    using (RegistryKey install = core.OpenSubKey(version + @"\InstallPath"))
                    {
                        if (install == null) continue;
                        string path = install.GetValue("ExecutablePath") as string;
                        if (String.IsNullOrEmpty(path))
                        {
                            string folder = install.GetValue("") as string;
                            if (!String.IsNullOrEmpty(folder)) path = Path.Combine(folder, "python.exe");
                        }
                        string result = Probe(path, "");
                        if (result != null) return result;
                    }
                }
            }
            catch { }
        }
        return Probe(FindOnPath("python.exe"), "");
    }

    internal static string ExtractApp()
    {
        byte[] payload;
        using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("amazon_music_winui.py"))
        using (var memory = new MemoryStream())
        {
            stream.CopyTo(memory);
            payload = memory.ToArray();
        }
        string digest;
        using (var sha = SHA256.Create()) digest = BitConverter.ToString(sha.ComputeHash(payload)).Replace("-", "").ToLowerInvariant();
        string folder = Path.Combine(State, "app", digest.Substring(0, 16));
        Directory.CreateDirectory(folder);
        string path = Path.Combine(folder, "amazon_music_winui.py");
        if (!File.Exists(path) || new FileInfo(path).Length != payload.Length) File.WriteAllBytes(path, payload);
        return path;
    }

    internal static string PythonVersion(string python)
    {
        using (var process = Process.Start(StartInfo(python, "-c " + Quote("import sys;print(str(sys.version_info.major)+'.'+str(sys.version_info.minor))"))))
        {
            string version = process.StandardOutput.ReadToEnd().Trim();
            process.WaitForExit();
            if (process.ExitCode != 0 || !Regex.IsMatch(version, @"^3\.(10|11|12|13)$")) throw new Exception("不支持此 Python 版本。");
            return version;
        }
    }

    internal static string ExtractDependencies(string python)
    {
        string version = PythonVersion(python);
        using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("dependencies.zip"))
        {
            string digest;
            using (var sha = SHA256.Create()) digest = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
            stream.Position = 0;
            string root = Path.Combine(State, "packages", digest.Substring(0,16), version);
            string marker = Path.Combine(root, ".ready");
            if (File.Exists(marker)) return root;
            Directory.CreateDirectory(root);
            string prefix = Path.GetFullPath(root) + Path.DirectorySeparatorChar;
            using (var archive = new ZipArchive(stream, ZipArchiveMode.Read))
            {
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    string relative = entry.FullName;
                    if (!(relative.StartsWith("common/", StringComparison.Ordinal) || relative.StartsWith("native/"+version+"/", StringComparison.Ordinal) || relative == "manifest.json")) continue;
                    string destination = Path.GetFullPath(Path.Combine(root, relative.Replace('/', Path.DirectorySeparatorChar)));
                    if (!destination.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) throw new Exception("内置依赖路径无效。");
                    if (String.IsNullOrEmpty(entry.Name)) { Directory.CreateDirectory(destination); continue; }
                    Directory.CreateDirectory(Path.GetDirectoryName(destination));
                    using (Stream input = entry.Open())
                    using (var output = File.Create(destination)) input.CopyTo(output);
                }
            }
            File.WriteAllText(marker, digest, Encoding.UTF8);
            return root;
        }
    }

    internal static void ConfigurePackages(ProcessStartInfo info, string root, string python)
    {
        string version = PythonVersion(python);
        info.EnvironmentVariables["PYTHONPATH"] = Path.Combine(root,"native",version) + ";" + Path.Combine(root,"common");
        info.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
        info.EnvironmentVariables["AMAZON_MUSIC_BUNDLED_PACKAGES"] = root;
    }

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            Directory.CreateDirectory(State);
            if (args.Length == 2 && args[0] == "--diagnose")
            {
                string python = FindPython();
                string source = ExtractApp();
                bool syntax = false;
                bool dependencies = false;
                if (python != null)
                {
                    string packages = ExtractDependencies(python);
                    var info = StartInfo(python, "-S -c " + Quote("import sys,pathlib,ast,socket;deny=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('network disabled'));socket.socket.connect=deny;socket.create_connection=deny;ast.parse(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'));from win32more.Microsoft.UI.Xaml import Window;import requests,mutagen,PIL.Image,brotli,yaml,google.protobuf,pywidevine;from Crypto.Cipher import AES;print('offline dependencies OK')") + " " + Quote(source));
                    ConfigurePackages(info, packages, python);
                    using (var process = Process.Start(info))
                    {
                        string output = process.StandardOutput.ReadToEnd();
                        string errors = process.StandardError.ReadToEnd();
                        process.WaitForExit();
                        syntax = dependencies = process.ExitCode == 0;
                        if (!dependencies) File.WriteAllText(args[1]+".error", output+"\r\n"+errors, Encoding.UTF8);
                    }
                }
                File.WriteAllText(args[1], "PythonFound=" + (python != null) + "\r\nEmbeddedSourceValid=" + syntax + "\r\nOfflineDependencies=" + dependencies + "\r\nBundledPython=False\r\n", Encoding.UTF8);
                return python != null && syntax && dependencies ? 0 : 1;
            }
            bool first;
            using (var mutex = new Mutex(true, @"Local\AmazonMusicWinUILauncher", out first))
            {
                if (!first)
                {
                    MessageBox.Show("下载器已在运行，请使用已打开的窗口。", "Amazon Music", MessageBoxButtons.OK, MessageBoxIcon.Information);
                    return 0;
                }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using (var splash = new StartupForm()) Application.Run(splash);
            }
            return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show("启动失败：" + error.Message, "Amazon Music", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}

internal sealed class StartupForm : Form
{
    private readonly Label status;
    private readonly Label detail;
    private bool appReady;
    private Process running;

    internal StartupForm()
    {
        Text = "Amazon Music";
        ClientSize = new Size(470, 190);
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        Font = new Font("Microsoft YaHei UI", 10);
        BackColor = Color.FromArgb(248, 250, 253);
        status = new Label { Text = "正在准备 Amazon Music…", Location = new Point(24, 22), Size = new Size(422, 28), Font = new Font(Font.FontFamily, 14, FontStyle.Bold) };
        detail = new Label { Text = "检查本机 Python 与 WinUI 环境", Location = new Point(24, 60), Size = new Size(422, 60) };
        var progress = new ProgressBar { Location = new Point(24, 133), Size = new Size(422, 8), Style = ProgressBarStyle.Marquee };
        Controls.Add(status); Controls.Add(detail); Controls.Add(progress);
        Shown += delegate { ThreadPool.QueueUserWorkItem(delegate { StartApp(); }); };
        FormClosing += delegate(object sender, FormClosingEventArgs e) {
            if (!appReady && e.CloseReason == CloseReason.UserClosing && running != null)
            {
                try
                {
                    if (!running.HasExited)
                    using (var stop = Process.Start(Launcher.StartInfo("taskkill.exe", "/PID " + running.Id + " /T /F"))) stop.WaitForExit(3000);
                }
                catch { }
            }
        };
    }

    private void UpdateDetail(string message)
    {
        if (IsDisposed || !IsHandleCreated) return;
        try { BeginInvoke((Action)delegate { if (!IsDisposed) detail.Text = message; }); } catch { }
    }

    private void Complete(string error)
    {
        if (IsDisposed || !IsHandleCreated) return;
        try
        {
            BeginInvoke((Action)delegate {
                appReady = true;
                if (error != null) MessageBox.Show(error, "Amazon Music", MessageBoxButtons.OK, MessageBoxIcon.Information);
                Close();
            });
        }
        catch { }
    }

    private void StartApp()
    {
        try
        {
            string python = Launcher.FindPython();
            if (python == null)
            {
                Complete("需要先安装 64 位 Python 3.10–3.13（推荐 3.12）。\n\n安装后重新打开本 EXE 即可。无需 CMD。\n\n官方下载：https://www.python.org/downloads/windows/");
                return;
            }
            string source = Launcher.ExtractApp();
            UpdateDetail("正在加载 EXE 内置依赖…\n已有登录状态会自动沿用。");
            string packages = Launcher.ExtractDependencies(python);
            using (var log = new StreamWriter(Path.Combine(Launcher.State, "startup.log"), false, new UTF8Encoding(false)))
            using (var process = new Process())
            {
                log.AutoFlush = true;
                process.StartInfo = Launcher.StartInfo(python, "-S -u " + Launcher.Quote(source) + " --state-dir " + Launcher.Quote(Launcher.State));
                Launcher.ConfigurePackages(process.StartInfo, packages, python);
                process.StartInfo.WorkingDirectory = Launcher.State;
                object sync = new object();
                DataReceivedEventHandler receive = delegate(object sender, DataReceivedEventArgs e) {
                    if (e.Data == null) return;
                    lock (sync) log.WriteLine(e.Data);
                    if (e.Data.Contains("\"event\": \"ui_ready\""))
                    {
                        appReady = true;
                        try { BeginInvoke((Action)delegate { Hide(); }); } catch { }
                    }
                };
                process.OutputDataReceived += receive;
                process.ErrorDataReceived += receive;
                process.Start();
                running = process;
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                process.WaitForExit();
                int code = process.ExitCode;
                Complete(code != 0 ? "启动未完成，请查看：\n" + Path.Combine(Launcher.State, "startup.log") : null);
            }
        }
        catch (Exception error) { Complete("启动失败：" + error.Message); }
    }
}
