// Compilado com /define:FOCO vira "Foco.exe", que abre o gravador de tela.
// "Reels Studio.exe": abre o aplicativo instalado e, com /desinstalar, remove o programa sem tocar nos vídeos.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

#if FOCO
[assembly: AssemblyTitle("Foco - Gravar tela")]
#else
[assembly: AssemblyTitle("Reels Studio")]
#endif
[assembly: AssemblyProduct("Reels Studio")]
[assembly: AssemblyVersion("1.0.0.0")]

static class Iniciador
{
#if FOCO
    const string Nome = "Foco", App = "foco_app.pyw";
#else
    const string Nome = "Reels Studio", App = "reels_app.pyw";
#endif
    const string Marca = "reels_instalado.txt";
    static readonly string[] Ambientes = { @"venv", @"plugins\audio", @"plugins\beat", @"plugins\scenes", @"plugins\subject" };

    // O Python de cada ambiente precisa saber a pasta onde está; assim a pasta também pode ser movida.
    static void AcertarPastas(string raiz)
    {
        string python = Path.Combine(raiz, @"Ferramentas\python\cpython-3.11");
        string texto = "home = " + python + "\r\nimplementation = CPython\r\nversion_info = 3.11\r\ninclude-system-site-packages = false\r\n";
        foreach (string ambiente in Ambientes)
        {
            string cfg = Path.Combine(raiz, "Ferramentas", ambiente, "pyvenv.cfg");
            if (!File.Exists(cfg) || File.ReadAllText(cfg) != texto)
                File.WriteAllText(cfg, texto, new UTF8Encoding(false));
        }
    }

    static void Avisar(string texto)
    {
        MessageBox.Show(texto, Nome, MessageBoxButtons.OK, MessageBoxIcon.Warning);
    }

    [STAThread]
    static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        string raiz = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        if (args.Length > 1 && args[0] == "/remover") return Remover(args[1], args.Length > 2 ? args[2] : null);
        if (args.Length > 0 && args[0] == "/desinstalar") return Desinstalar(raiz);
        try
        {
            string python = Path.Combine(raiz, @"Ferramentas\venv\Scripts\pythonw.exe");
            string app = Path.Combine(raiz, "Aplicativo", App);
            if (!File.Exists(python) || !File.Exists(app))
            {
                Avisar("Faltam arquivos do " + Nome + " nesta pasta. Rode o instalador do Reels Studio de novo.");
                return 1;
            }
            AcertarPastas(raiz);
            if (args.Length > 0 && args[0] == "/preparar") return 0;
            // O mesmo Python com o nome e o ícone do programa, para o Gerenciador de Tarefas mostrar certo.
            string proprio = Path.Combine(raiz, @"Ferramentas\python\cpython-3.11", Nome + ".exe");
            bool temProprio = File.Exists(proprio);
            ProcessStartInfo inicio = new ProcessStartInfo(temProprio ? proprio : python, "\"" + app + "\"" + (args.Length > 0 && args[0] == "--escondido" ? " --escondido" : ""));
            inicio.WorkingDirectory = raiz;
            inicio.UseShellExecute = false;
            foreach (string nome in new[] { "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP" })
                inicio.EnvironmentVariables.Remove(nome);  // outro Python do computador não interfere
            if (temProprio) inicio.EnvironmentVariables["__PYVENV_LAUNCHER__"] = python;
            Process.Start(inicio);
            return 0;
        }
        catch (Exception erro)
        {
            Avisar("Não consegui abrir o " + Nome + ".\n\n" + erro.Message);
            return 1;
        }
    }

    static int Desinstalar(string raiz)
    {
        if (!File.Exists(Path.Combine(raiz, Marca))) { Avisar("Esta pasta não foi criada pelo instalador."); return 1; }
        if (MessageBox.Show("Remover o Reels Studio e o Foco deste computador?\n\nSeus vídeos, fotos e filtros (Prontos, Referencias, Fotos, Cortados, Filtros e Projetos) ficam na pasta:\n" + raiz,
            Nome, MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return 0;
        // Roda de uma cópia temporária para poder apagar o próprio arquivo.
        string copia = Path.Combine(Path.GetTempPath(), "ReelsStudio_remover_" + Guid.NewGuid().ToString("N") + ".exe");
        File.Copy(Application.ExecutablePath, copia);
        Process.Start(new ProcessStartInfo(copia, "/remover \"" + raiz + "\"") { UseShellExecute = false, WorkingDirectory = Path.GetTempPath() });
        return 0;
    }

    // pastaTeste: procura os atalhos só nessa pasta, sem mexer no resto do Windows nem mostrar aviso.
    static int Remover(string raiz, string pastaTeste)
    {
        if (!File.Exists(Path.Combine(raiz, Marca))) return 1;
        Thread.Sleep(1500);
        TirarLembretes(raiz);
        try
        {
            // Só o que o instalador colocou; as pastas com arquivos da pessoa ficam.
            foreach (string pasta in new[] { "Aplicativo", "Ferramentas", "Modelos" })
            {
                string alvo = Path.Combine(raiz, pasta);
                if (Directory.Exists(alvo)) Directory.Delete(alvo, true);
            }
            foreach (string nome in new[] { "Reels Studio.exe", "Foco.exe", "LEIA-ME.txt", "Licencas.txt", "editar_reels.log", ".editar_reels.lock", "reels_app_erro.log", "foco_erro.log" })
                File.Delete(Path.Combine(raiz, nome));
            foreach (string pasta in new[] { "Brutos", "Prontos", "Processados", "Projetos", "Referencias", "Fotos", "Temp", "Cortados", "Filtros" })
            {
                string alvo = Path.Combine(raiz, pasta);
                if (Directory.Exists(alvo) && Directory.GetFileSystemEntries(alvo).Length == 0) Directory.Delete(alvo);
            }
            File.Delete(Path.Combine(raiz, Marca));
            if (Directory.GetFileSystemEntries(raiz).Length == 0) Directory.Delete(raiz);
        }
        catch (Exception erro)
        {
            Avisar("Feche o Reels Studio e o Foco e tente remover de novo.\n\n" + erro.Message);
            return 1;
        }
        string[] lugares = pastaTeste != null ? new[] { pastaTeste } : new[] {
            Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), Environment.GetFolderPath(Environment.SpecialFolder.Programs) };
        foreach (string lugar in lugares)
            foreach (string nome in new[] { "Reels Studio.lnk", "Foco - Gravar tela.lnk" })
            {
                string atalho = Path.Combine(lugar, nome);
                if (File.Exists(atalho) && AtalhoDaqui(atalho, raiz)) File.Delete(atalho);
            }
        if (pastaTeste != null) return 0;
        Registry.CurrentUser.DeleteSubKeyTree(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\ReelsStudio", false);
        foreach (string chaveAbrir in new[] { @"SystemFileAssociations\.psd\shell\ReelsStudio", @"SystemFileAssociations\image\shell\ReelsStudio", @"SystemFileAssociations\video\shell\ReelsStudio", "ReelsStudio.Video", ".reels" })
            Registry.CurrentUser.DeleteSubKeyTree(@"Software\Classes\" + chaveAbrir, false);
        using (RegistryKey chave = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Run", true))
        {
            string valor = chave == null ? null : chave.GetValue("Foco") as string;
            if (valor != null && valor.StartsWith("\"" + raiz + "\\", StringComparison.OrdinalIgnoreCase)) chave.DeleteValue("Foco", false);
        }
        MessageBox.Show("O Reels Studio foi removido.", Nome, MessageBoxButtons.OK, MessageBoxIcon.Information);
        return 0;
    }

    static string Agendador(string pedido)
    {
        ProcessStartInfo info = new ProcessStartInfo("schtasks.exe", pedido) { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true,
            StandardOutputEncoding = Encoding.GetEncoding(System.Globalization.CultureInfo.CurrentCulture.TextInfo.OEMCodePage) };  // sem isso, pasta com acento não bate
        using (Process processo = Process.Start(info))
        {
            string saida = processo.StandardOutput.ReadToEnd();
            processo.WaitForExit();
            return saida;
        }
    }

    // Lembretes do calendário: só os que abrem o programa desta pasta. O calendario.json continua em Projetos.
    static void TirarLembretes(string raiz)
    {
        try
        {
            foreach (string linha in Agendador("/query /fo csv /nh").Split('\n'))
            {
                string nome = linha.Trim().Split(',')[0].Trim('"');
                if (!nome.StartsWith(@"\ReelsStudio_")) continue;
                if (Agendador("/query /xml /tn \"" + nome + "\"").IndexOf(raiz.TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase) >= 0)
                    Agendador("/delete /f /tn \"" + nome + "\"");
            }
        }
        catch (Exception) { }  // sem o agendador, a remoção segue
    }

    static bool AtalhoDaqui(string atalho, string raiz)
    {
        try
        {
            dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
            string destino = shell.CreateShortcut(atalho).TargetPath;
            return destino.StartsWith(raiz + "\\", StringComparison.OrdinalIgnoreCase);
        }
        catch (Exception) { return false; }
    }
}
