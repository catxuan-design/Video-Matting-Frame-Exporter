using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

namespace FolderLauncher {
    internal static class BootstrapProgram {
        [STAThread]
        private static int Main() {
            string root = Path.GetDirectoryName(Application.ExecutablePath);
            try {
                string entry = Path.Combine(root, "program", "app_runtime.exe");
                if (!File.Exists(entry)) throw new FileNotFoundException("软件包不完整，请保留整个软件文件夹。缺少程序：", entry);
                ProcessStartInfo start = new ProcessStartInfo(entry);
                start.WorkingDirectory = root;
                start.UseShellExecute = false;
                start.CreateNoWindow = true;
                start.EnvironmentVariables["WEBUI_APP_ROOT"] = root;
                start.EnvironmentVariables["WEBUI_LAUNCHER_PID"] = Process.GetCurrentProcess().Id.ToString();
                using (Process child = Process.Start(start)) {
                    if (child == null) throw new InvalidOperationException("业务程序未能启动。");
                }
                return 0;
            } catch (Exception error) {
                string message = error.ToString();
                try {
                    string logs = Path.Combine(root, "logs");
                    Directory.CreateDirectory(logs);
                    File.AppendAllText(Path.Combine(logs, "launcher.log"), DateTime.Now.ToString("s") + " " + message + Environment.NewLine, Encoding.UTF8);
                } catch { }
                MessageBox.Show(message, BuildInfo.DisplayName + " v" + BuildInfo.Version + " - 启动失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
    }
}
