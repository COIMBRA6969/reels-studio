// Instalador único do Reels Studio. Os arquivos vão grudados no fim deste .exe (veja montar.py).
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Instalador do Reels Studio")]
[assembly: AssemblyProduct("Reels Studio")]
[assembly: AssemblyVersion("1.0.0.0")]

class Item
{
    public long Tamanho;
    public string Soma;
    public string[] Caminhos;
}

class Bloco { public int Guardado, Real; }

// Leitor de LZMA (o formato do 7-Zip, de domínio público), só com o que o instalador usa: lc=3, lp=0, pb=2.
class Lzma
{
    const int Topo = 1 << 24;
    readonly byte[] de, para;
    int lido, escrito;
    uint faixa = 0xFFFFFFFF, codigo;

    Lzma(byte[] entrada, int tamanho) { de = entrada; para = new byte[tamanho]; }

    public static byte[] Abrir(byte[] entrada, int tamanho)
    {
        Lzma l = new Lzma(entrada, tamanho);
        try { l.Tudo(); }
        catch (IndexOutOfRangeException) { throw new InvalidDataException("O instalador chegou com defeito. Baixe ou copie o arquivo de novo."); }
        return l.para;
    }

    static ushort[] Novo(int n) { ushort[] p = new ushort[n]; for (int i = 0; i < n; i++) p[i] = 1024; return p; }

    int Bit(ushort[] p, int i)
    {
        uint v = p[i], limite = (faixa >> 11) * v;
        int bit;
        if (codigo < limite) { faixa = limite; p[i] = (ushort)(v + ((2048 - v) >> 5)); bit = 0; }
        else { faixa -= limite; codigo -= limite; p[i] = (ushort)(v - (v >> 5)); bit = 1; }
        if (faixa < Topo) { faixa <<= 8; codigo = (codigo << 8) | de[lido++]; }
        return bit;
    }

    int Arvore(ushort[] p, int inicio, int bits)
    {
        int m = 1;
        for (int i = 0; i < bits; i++) m = (m << 1) | Bit(p, inicio + m);
        return m - (1 << bits);
    }

    int Inversa(ushort[] p, int inicio, int bits)
    {
        int m = 1, valor = 0;
        for (int i = 0; i < bits; i++) { int b = Bit(p, inicio + m); m = (m << 1) | b; valor |= b << i; }
        return valor;
    }

    class Tamanhos { public ushort[] Escolha = Novo(2), Baixo = Novo(16 * 8), Medio = Novo(16 * 8), Alto = Novo(256); }

    int Tamanho(Tamanhos t, int lugar)
    {
        if (Bit(t.Escolha, 0) == 0) return 2 + Arvore(t.Baixo, lugar * 8, 3);
        if (Bit(t.Escolha, 1) == 0) return 10 + Arvore(t.Medio, lugar * 8, 3);
        return 18 + Arvore(t.Alto, 0, 8);
    }

    void Tudo()
    {
        ushort[] literal = Novo(0x300 << 3), igual = Novo(12 << 4), repete = Novo(12), rep0 = Novo(12), rep0longo = Novo(12 << 4), rep1 = Novo(12),
            rep2 = Novo(12), casa = Novo(4 * 64), especial = Novo(128), alinha = Novo(16);
        Tamanhos normal = new Tamanhos(), repetido = new Tamanhos();
        int estado = 0, d0 = 0, d1 = 0, d2 = 0, d3 = 0;
        lido = 1;
        for (int i = 0; i < 4; i++) codigo = (codigo << 8) | de[lido++];
        while (escrito < para.Length)
        {
            int lugar = escrito & 3, n;
            if (Bit(igual, (estado << 4) + lugar) == 0)
            {
                int inicio = 0x300 * ((escrito > 0 ? para[escrito - 1] : 0) >> 5), m = 1;
                if (estado >= 7)
                {
                    int par = para[escrito - d0 - 1];
                    while (m < 0x100)
                    {
                        int bitPar = (par >> 7) & 1; par <<= 1;
                        int b = Bit(literal, inicio + ((1 + bitPar) << 8) + m);
                        m = (m << 1) | b;
                        if (b != bitPar) break;
                    }
                }
                while (m < 0x100) m = (m << 1) | Bit(literal, inicio + m);
                para[escrito++] = (byte)m;
                estado = estado < 4 ? 0 : estado < 10 ? estado - 3 : estado - 6;
                continue;
            }
            if (Bit(repete, estado) != 0)
            {
                if (Bit(rep0, estado) == 0)
                {
                    if (Bit(rep0longo, (estado << 4) + lugar) == 0)
                    {
                        estado = estado < 7 ? 9 : 11;
                        para[escrito] = para[escrito - d0 - 1];
                        escrito++;
                        continue;
                    }
                }
                else
                {
                    int d;
                    if (Bit(rep1, estado) == 0) d = d1;
                    else { if (Bit(rep2, estado) == 0) d = d2; else { d = d3; d3 = d2; } d2 = d1; }
                    d1 = d0; d0 = d;
                }
                n = Tamanho(repetido, lugar);
                estado = estado < 7 ? 8 : 11;
            }
            else
            {
                d3 = d2; d2 = d1; d1 = d0;
                n = Tamanho(normal, lugar);
                estado = estado < 7 ? 7 : 10;
                int faixaCasa = Arvore(casa, Math.Min(n - 2, 3) * 64, 6);
                if (faixaCasa < 4) d0 = faixaCasa;
                else
                {
                    int bits = (faixaCasa >> 1) - 1;
                    uint d = (uint)(2 | (faixaCasa & 1)) << bits;
                    if (faixaCasa < 14) d += (uint)Inversa(especial, (int)d - faixaCasa, bits);
                    else
                    {
                        uint direto = 0;
                        for (int i = 0; i < bits - 4; i++)
                        {
                            faixa >>= 1;
                            uint t = (codigo - faixa) >> 31;
                            codigo -= faixa & (t - 1);
                            direto = (direto << 1) | (1 - t);
                            if (faixa < Topo) { faixa <<= 8; codigo = (codigo << 8) | de[lido++]; }
                        }
                        d += (direto << 4) + (uint)Inversa(alinha, 0, 4);
                    }
                    d0 = (int)d;
                }
            }
            for (int fim = escrito + n; escrito < fim; escrito++) para[escrito] = para[escrito - d0 - 1];
        }
    }
}

class Pacote
{
    public readonly List<Item> Itens = new List<Item>();
    readonly List<Bloco> blocos = new List<Bloco>();
    long comeco;
    public long Total;     // bytes escritos
    readonly string arquivo;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CreateHardLink(string novo, string existente, IntPtr nada);

    public Pacote(string caminho)
    {
        arquivo = caminho;
        using (FileStream f = Abrir())
        {
            byte[] fim = new byte[24];
            f.Seek(-24, SeekOrigin.End);
            Ler(f, fim, 24);
            if (Encoding.ASCII.GetString(fim, 0, 8) != "REELSPK2")
                throw new InvalidDataException("O instalador está incompleto. Baixe ou copie o arquivo de novo.");
            f.Seek(BitConverter.ToInt64(fim, 8), SeekOrigin.Begin);
            byte[] indice = new byte[BitConverter.ToInt32(fim, 16)];
            Ler(f, indice, indice.Length);
            using (StreamReader linhas = new StreamReader(new DeflateStream(new MemoryStream(indice), CompressionMode.Decompress), Encoding.UTF8))
            {
                string linha = linhas.ReadLine();
                string[] cabeca = linha.Split('\t');
                comeco = long.Parse(cabeca[0]);
                foreach (string bloco in cabeca[1].Split(','))
                {
                    string[] par = bloco.Split(':');
                    blocos.Add(new Bloco { Guardado = int.Parse(par[0]), Real = int.Parse(par[1]) });
                }
                while ((linha = linhas.ReadLine()) != null)
                {
                    string[] p = linha.Split('\t');
                    Item item = new Item();
                    item.Tamanho = long.Parse(p[0]); item.Soma = p[1];
                    item.Caminhos = new string[p.Length - 2];
                    Array.Copy(p, 2, item.Caminhos, 0, item.Caminhos.Length);
                    Itens.Add(item);
                    Total += item.Tamanho;
                }
            }
        }
    }

    FileStream Abrir() { return new FileStream(arquivo, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20); }

    static void Ler(Stream f, byte[] destino, int quanto)
    {
        int lido = 0;
        while (lido < quanto)
        {
            int n = f.Read(destino, lido, quanto - lido);
            if (n <= 0) throw new InvalidDataException("O instalador está incompleto. Baixe ou copie o arquivo de novo.");
            lido += n;
        }
    }

    public void Extrair(string pasta, Action<long> andou, Func<bool> parar)
    {
        long feito = 0;
        string raiz = Path.GetFullPath(pasta).TrimEnd('\\') + "\\";
        HashSet<string> pastas = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        // Os arquivos vêm emendados, em blocos. Abre alguns blocos adiante enquanto grava.
        Queue<Task<byte[]>> fila = new Queue<Task<byte[]>>();
        int proximo = 0, usado = 0, adiante = Math.Max(1, Math.Min(4, Environment.ProcessorCount - 1));
        byte[] real = new byte[0];
        using (FileStream f = Abrir())
        {
            f.Seek(comeco, SeekOrigin.Begin);
            foreach (Item item in Itens)
            {
                if (parar()) throw new OperationCanceledException();
                string primeiro = null;
                foreach (string relativo in item.Caminhos)
                {
                    string alvo = Path.GetFullPath(raiz + relativo);
                    if (!alvo.StartsWith(raiz, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException("Caminho inválido no pacote.");
                    string dono = Path.GetDirectoryName(alvo);
                    if (pastas.Add(dono)) Directory.CreateDirectory(dono);
                    if (File.Exists(alvo)) File.Delete(alvo);
                    if (primeiro != null)
                    {
                        // Bibliotecas repetidas ocupam espaço uma vez só.
                        if (!CreateHardLink(alvo, primeiro, IntPtr.Zero)) File.Copy(primeiro, alvo);
                        continue;
                    }
                    using (SHA256 soma = SHA256.Create())
                    {
                        using (FileStream saida = new FileStream(alvo, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 16))
                            for (long falta = item.Tamanho; falta > 0; )
                            {
                                if (parar()) throw new OperationCanceledException();
                                if (usado == real.Length)
                                {
                                    while (fila.Count < adiante && proximo < blocos.Count)
                                    {
                                        Bloco bloco = blocos[proximo++];
                                        byte[] guardado = new byte[bloco.Guardado];
                                        Ler(f, guardado, guardado.Length);
                                        fila.Enqueue(Task.Factory.StartNew(delegate { return guardado.Length == bloco.Real ? guardado : Lzma.Abrir(guardado, bloco.Real); }));
                                    }
                                    try { real = fila.Dequeue().Result; } catch (AggregateException erro) { throw erro.InnerException; }
                                    usado = 0;
                                }
                                int parte = (int)Math.Min(Math.Min(falta, real.Length - usado), 4 << 20);
                                soma.TransformBlock(real, usado, parte, null, 0);
                                saida.Write(real, usado, parte);
                                usado += parte; falta -= parte; feito += parte;
                                andou(feito);
                            }
                        soma.TransformFinalBlock(new byte[0], 0, 0);
                        if (BitConverter.ToString(soma.Hash).Replace("-", "").ToLowerInvariant() != item.Soma)
                            throw new InvalidDataException("O instalador chegou com defeito. Baixe ou copie o arquivo de novo.");
                    }
                    primeiro = alvo;
                }
            }
        }
    }
}

static class Tarefas
{
    public const string Marca = "reels_instalado.txt";
    public static readonly string[] PastasDaPessoa = { "Brutos", "Prontos", "Processados", "Projetos", "Referencias", "Fotos", "Temp", "Cortados", "Filtros" };
    public const string AtalhoFoco = "Foco - Gravar tela.lnk";
    const string Registro = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\ReelsStudio";

    [DllImport("kernel32.dll")] static extern bool IsProcessorFeaturePresent(uint recurso);

    public static string Problema(string pasta, long total)
    {
        if (!Environment.Is64BitOperatingSystem || Environment.OSVersion.Version.Major < 6 || (Environment.OSVersion.Version.Major == 6 && Environment.OSVersion.Version.Minor < 2))
            return "O Reels Studio precisa do Windows 10 ou 11 de 64 bits.";
        string cheia;
        try { cheia = Path.GetFullPath(pasta).TrimEnd('\\'); } catch (Exception) { return "Escolha uma pasta válida."; }
        if (cheia.Length < 4 || cheia[1] != ':') return "Escolha uma pasta dentro de um disco, como C:\\ReelsStudio.";
        if (cheia.Length > 60) return "O caminho da pasta é comprido demais. Use algo curto, como C:\\ReelsStudio.";
        foreach (char letra in cheia)
            if (letra > 126) return "Use uma pasta sem acento no nome, como C:\\ReelsStudio.";
        if (Directory.Exists(cheia) && !File.Exists(Path.Combine(cheia, Marca)) && Directory.GetFileSystemEntries(cheia).Length > 0)
            return "Essa pasta já tem outros arquivos. Escolha uma pasta nova ou vazia.";
        DriveInfo disco = new DriveInfo(cheia.Substring(0, 1));
        if (!disco.IsReady) return "Esse disco não está disponível.";
        if (disco.AvailableFreeSpace < total + (3L << 30))
            return "Falta espaço no disco " + cheia.Substring(0, 2) + " São necessários " + Gb(total + (3L << 30)) + " livres.";
        return null;
    }

    public static string Gb(long bytes) { return (bytes / 1073741824.0).ToString("0.0").Replace('.', ',') + " GB"; }

    // O Foco usa os mesmos arquivos do editor: a escolha só põe ou tira os atalhos dele.
    // pastaTeste: põe os atalhos nessa pasta e não mexe no resto do Windows (só para testar).
    public static void Instalar(Pacote pacote, string pasta, bool atalhos, bool foco, string pastaTeste, Action<long> andou, Func<bool> parar)
    {
        pasta = Path.GetFullPath(pasta).TrimEnd('\\');
        bool nova = !File.Exists(Path.Combine(pasta, Marca));
        Directory.CreateDirectory(pasta);
        File.WriteAllText(Path.Combine(pasta, Marca), "Pasta criada pelo instalador do Reels Studio.\r\n");
        try
        {
            if (!nova)
            {
                // Atualização: programas antigos saem; preferências (.json) e arquivos da pessoa ficam.
                string programa = Path.Combine(pasta, "Aplicativo");
                if (Directory.Exists(programa))
                    foreach (string velha in Directory.GetFiles(programa, "*.py*")) File.Delete(velha);
            }
            pacote.Extrair(pasta, andou, parar);
        }
        catch (OperationCanceledException)
        {
            if (nova) Desfazer(pasta);
            throw;
        }
        foreach (string nome in PastasDaPessoa) Directory.CreateDirectory(Path.Combine(pasta, nome));
        string exe = Path.Combine(pasta, "Reels Studio.exe");
        using (Process p = Process.Start(new ProcessStartInfo(exe, "/preparar") { UseShellExecute = false }))
        {
            p.WaitForExit();
            if (p.ExitCode != 0) throw new InvalidOperationException("Não consegui preparar o programa.");
        }
        if (!atalhos) return;
        string[] lugares = pastaTeste != null ? new[] { pastaTeste } : new[] {
            Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), Environment.GetFolderPath(Environment.SpecialFolder.Programs) };
        foreach (string lugar in lugares)
        {
            Atalho(Path.Combine(lugar, "Reels Studio.lnk"), pasta, "Reels Studio.exe", "reels_app.pyw", "reels_studio.ico");
            string gravador = Path.Combine(lugar, AtalhoFoco);
            if (foco) Atalho(gravador, pasta, "Foco.exe", "foco_app.pyw", "foco_escuro.ico");
            else if (File.Exists(gravador) && AtalhoDaqui(gravador, pasta)) File.Delete(gravador);
        }
        if (pastaTeste != null) return;
        using (RegistryKey chave = Registry.CurrentUser.CreateSubKey(Registro))
        {
            chave.SetValue("Foco", foco ? 1 : 0, RegistryValueKind.DWord);
            chave.SetValue("DisplayName", "Reels Studio");
            chave.SetValue("DisplayVersion", "1.0");
            chave.SetValue("DisplayIcon", exe);
            chave.SetValue("InstallLocation", pasta);
            chave.SetValue("UninstallString", "\"" + exe + "\" /desinstalar");
            chave.SetValue("EstimatedSize", (int)(pacote.Total / 1024), RegistryValueKind.DWord);
            chave.SetValue("NoModify", 1, RegistryValueKind.DWord);
            chave.SetValue("NoRepair", 1, RegistryValueKind.DWord);
        }
    }

    // A IA do roteiro não vem no instalador. Sem internet, o programa baixa no primeiro roteiro.
    public static bool Baixar(string pasta, Action<int> andou, Func<bool> parar)
    {
        ProcessStartInfo inicio = new ProcessStartInfo(Path.Combine(pasta, @"Ferramentas\venv\Scripts\python.exe"),
            "-I -u \"" + Path.Combine(pasta, @"Aplicativo\reels_baixar.py") + "\"")
        { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, WorkingDirectory = pasta };
        try
        {
            using (Process p = Process.Start(inicio))
            {
                p.OutputDataReceived += delegate(object quem, DataReceivedEventArgs e) { int parte; if (int.TryParse(e.Data, out parte)) andou(parte); };
                p.BeginOutputReadLine();
                while (!p.WaitForExit(200))
                    if (parar()) { p.Kill(); p.WaitForExit(); return false; }
                return p.ExitCode == 0;
            }
        }
        catch (Exception) { return false; }  // o programa já está instalado; isto nunca derruba a instalação
    }

    static void Atalho(string caminho, string pasta, string programa, string app, string icone)
    {
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        dynamic atalho = shell.CreateShortcut(caminho);
        atalho.TargetPath = Path.Combine(pasta, programa);
        atalho.Arguments = "\"" + Path.Combine(pasta, "Aplicativo", app) + "\"";  // o app usa isto para trocar o ícone com o tema
        atalho.WorkingDirectory = pasta;
        atalho.IconLocation = Path.Combine(pasta, "Aplicativo", icone) + ",0";
        atalho.Save();
    }

    static bool AtalhoDaqui(string caminho, string pasta)
    {
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        string destino = shell.CreateShortcut(caminho).TargetPath;
        return destino.StartsWith(pasta + "\\", StringComparison.OrdinalIgnoreCase);
    }

    // Quem já instalou sem o Foco encontra a caixa como deixou; na primeira vez ela vem marcada.
    public static bool FocoAntes()
    {
        using (RegistryKey chave = Registry.CurrentUser.OpenSubKey(Registro))
            return chave == null || !0.Equals(chave.GetValue("Foco"));
    }

    static void Desfazer(string pasta)
    {
        try
        {
            foreach (string nome in new[] { "Aplicativo", "Ferramentas", "Modelos" })
                if (Directory.Exists(Path.Combine(pasta, nome))) Directory.Delete(Path.Combine(pasta, nome), true);
            foreach (string nome in new[] { "Reels Studio.exe", "Foco.exe", "LEIA-ME.txt", "Licencas.txt", Marca }) File.Delete(Path.Combine(pasta, nome));
            if (Directory.GetFileSystemEntries(pasta).Length == 0) Directory.Delete(pasta);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}

class Janela : Form
{
    static readonly Color Fundo = Color.FromArgb(17, 17, 19), Campo = Color.FromArgb(32, 32, 36), Texto = Color.White,
        Fraco = Color.FromArgb(170, 170, 178), Vermelho = Color.FromArgb(222, 45, 45);
    readonly Pacote pacote;
    readonly TextBox caminho = new TextBox();
    readonly Label aviso = new Label();
    readonly Button mudar = new Button(), agir = new Button();
    readonly CheckBox foco = new CheckBox();
    readonly Panel trilho = new Panel(), barra = new Panel();
    volatile bool instalando, cancelar, baixando;
    bool pronto;

    public Janela(Pacote p, string pasta)
    {
        pacote = p;
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        Text = "Instalar Reels Studio";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        Font = new Font("Segoe UI", 10);
        BackColor = Fundo; ForeColor = Texto;
        FormBorderStyle = FormBorderStyle.FixedSingle; MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(560, 344);
        PictureBox logo = new PictureBox { Bounds = new Rectangle(28, 26, 56, 56), SizeMode = PictureBoxSizeMode.Zoom, Image = new Icon(Icon, 256, 256).ToBitmap() };
        Label titulo = new Label { Text = "Reels Studio", Font = new Font("Segoe UI", 18, FontStyle.Bold), Bounds = new Rectangle(98, 22, 430, 36) };
        Label sub = new Label { Text = "Clique em Instalar. O resto é automático.", ForeColor = Fraco, Bounds = new Rectangle(100, 58, 430, 24) };
        Label onde = new Label { Text = "Instalar em", ForeColor = Fraco, Bounds = new Rectangle(28, 108, 300, 22) };
        caminho.Text = pasta; caminho.BackColor = Campo; caminho.ForeColor = Texto; caminho.BorderStyle = BorderStyle.FixedSingle;
        caminho.Bounds = new Rectangle(28, 132, 396, 27);
        Botao(mudar, "Mudar", Campo, new Rectangle(436, 130, 96, 30));
        mudar.Click += delegate
        {
            using (FolderBrowserDialog d = new FolderBrowserDialog { Description = "Escolha o disco ou a pasta. O instalador cria a pasta ReelsStudio dentro." })
                if (d.ShowDialog(this) == DialogResult.OK) caminho.Text = Path.Combine(d.SelectedPath, "ReelsStudio");
        };
        foco.Text = "Instalar também o Foco, para gravar a tela do computador"; foco.Checked = Tarefas.FocoAntes();
        foco.ForeColor = Texto; foco.Bounds = new Rectangle(28, 170, 504, 28); foco.Cursor = Cursors.Hand;
        aviso.Text = "Ocupa " + Tarefas.Gb(pacote.Total) + ". Leva alguns minutos."; aviso.ForeColor = Fraco;
        aviso.Bounds = new Rectangle(28, 210, 504, 46);
        trilho.Bounds = new Rectangle(28, 264, 504, 6); trilho.BackColor = Campo; trilho.Visible = false;
        barra.BackColor = Vermelho; barra.Location = Point.Empty; barra.Size = new Size(0, 6); trilho.Controls.Add(barra);
        Botao(agir, "Instalar", Vermelho, new Rectangle(382, 288, 150, 36));
        agir.Click += delegate { Agir(); };
        Controls.AddRange(new Control[] { logo, titulo, sub, onde, caminho, mudar, foco, aviso, trilho, agir });
        AcceptButton = agir;
        Shown += delegate { agir.Focus(); };
        FormClosing += delegate(object quem, FormClosingEventArgs e)
        {
            if (!instalando) return;
            e.Cancel = true;
            if (baixando) { cancelar = true; return; }
            Cancelar();
        };
    }

    static void Botao(Button b, string texto, Color cor, Rectangle lugar)
    {
        b.Text = texto; b.BackColor = cor; b.ForeColor = Texto; b.FlatStyle = FlatStyle.Flat; b.FlatAppearance.BorderSize = 0; b.Bounds = lugar;
    }

    void Cancelar()
    {
        if (cancelar || MessageBox.Show(this, "Parar a instalação?", Text, MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
        cancelar = true;
        aviso.Text = "Parando…";
    }

    void Agir()
    {
        if (baixando) { cancelar = true; return; }  // "Deixar para depois"
        if (instalando) { Cancelar(); return; }
        string pasta = caminho.Text.Trim();
        if (pronto)
        {
            Process.Start(new ProcessStartInfo(Path.Combine(pasta, "Reels Studio.exe")) { UseShellExecute = false, WorkingDirectory = pasta });
            Close();
            return;
        }
        string problema = Tarefas.Problema(pasta, pacote.Total);
        if (problema != null) { aviso.ForeColor = Color.FromArgb(255, 120, 110); aviso.Text = problema; return; }
        instalando = true; cancelar = false;
        caminho.Enabled = mudar.Enabled = foco.Enabled = false; bool comFoco = foco.Checked; trilho.Visible = true; aviso.ForeColor = Fraco; aviso.Text = "Instalando… 0%"; agir.Text = "Cancelar"; agir.BackColor = Campo;
        Thread t = new Thread(delegate()
        {
            string erro = null; bool parado = false; int ultimo = -1;
            try
            {
                Tarefas.Instalar(pacote, pasta, true, comFoco, null, delegate(long feito)
                {
                    int parte = (int)(feito * 1000 / Math.Max(1, pacote.Total));
                    if (parte == ultimo) return;
                    ultimo = parte;
                    BeginInvoke((Action)delegate
                    {
                        barra.Width = trilho.Width * parte / 1000;
                        if (!cancelar) aviso.Text = parte >= 1000 ? "Terminando…" : "Instalando… " + parte / 10 + "%";
                    });
                }, delegate { return cancelar; });
                cancelar = false; baixando = true;
                BeginInvoke((Action)delegate { barra.Width = 0; aviso.Text = "Baixando a IA do roteiro… 0%"; agir.Text = "Baixar depois"; });
                Tarefas.Baixar(pasta, delegate(int parte)
                {
                    BeginInvoke((Action)delegate { if (instalando) { barra.Width = trilho.Width * parte / 1000; aviso.Text = "Baixando a IA do roteiro… " + parte / 10 + "%"; } });
                }, delegate { return cancelar; });
                baixando = false;
            }
            catch (OperationCanceledException) { parado = true; }
            catch (UnauthorizedAccessException) { erro = "O Windows não deixou gravar nessa pasta. Feche o Reels Studio e o Foco, se estiverem abertos, ou escolha outra pasta."; }
            catch (Exception e) { erro = e.Message; }
            BeginInvoke((Action)delegate { Terminou(erro, parado); });
        });
        t.SetApartmentState(ApartmentState.STA);
        t.IsBackground = true;
        t.Start();
    }

    void Terminou(string erro, bool parado)
    {
        instalando = baixando = false;
        agir.BackColor = Vermelho;
        if (erro != null || parado)
        {
            caminho.Enabled = mudar.Enabled = foco.Enabled = true; trilho.Visible = false; barra.Width = 0; agir.Text = "Instalar";
            aviso.ForeColor = parado ? Fraco : Color.FromArgb(255, 120, 110);
            aviso.Text = parado ? "Instalação cancelada." : erro;
            return;
        }
        pronto = true; barra.Width = trilho.Width; aviso.ForeColor = Texto;
        aviso.Text = foco.Checked ? "Pronto! O Reels Studio e o Foco estão na Área de Trabalho. A primeira abertura demora um pouco mais."
            : "Pronto! O atalho está na Área de Trabalho. A primeira abertura demora um pouco mais.";
        agir.Text = "Abrir";
        Agir();  // abre o programa sozinho
    }
}

static class Programa
{
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();

    [STAThread]
    static int Main(string[] args)
    {
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        string pasta = null, pastaTeste = null; bool silencioso = false, atalhos = true, foco = true, baixar = true;
        foreach (string a in args)
        {
            if (a.StartsWith("/pasta=")) pasta = a.Substring(7);
            else if (a == "/silencioso") silencioso = true;
            else if (a == "/sematalho") atalhos = false;
            else if (a == "/semfoco") foco = false;
            else if (a == "/sembaixar") baixar = false;
            else if (a.StartsWith("/pastaatalhos=")) pastaTeste = a.Substring(14);
        }
        try
        {
            Pacote pacote = new Pacote(Application.ExecutablePath);
            if (pasta == null) pasta = Escolha(pacote.Total);
            if (silencioso)
            {
                string problema = Tarefas.Problema(pasta, pacote.Total);
                if (problema != null) { Console.Error.WriteLine(problema); return 2; }
                Tarefas.Instalar(pacote, pasta, atalhos, foco, pastaTeste, delegate { }, delegate { return false; });
                if (baixar && !Tarefas.Baixar(Path.GetFullPath(pasta), delegate { }, delegate { return false; })) return 3;
                return 0;
            }
            Application.Run(new Janela(pacote, pasta));
            return 0;
        }
        catch (Exception erro)
        {
            if (silencioso) { Console.Error.WriteLine(erro); return 1; }
            MessageBox.Show(erro.Message, "Instalar Reels Studio", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    // C: quando cabe; senão o disco fixo com mais espaço. Quem já instalou volta para a mesma pasta.
    static string Escolha(long total)
    {
        using (RegistryKey chave = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\ReelsStudio"))
        {
            string antes = chave == null ? null : chave.GetValue("InstallLocation") as string;
            if (antes != null && File.Exists(Path.Combine(antes, Tarefas.Marca))) return antes;
        }
        string melhor = "C"; long espaco = 0;
        foreach (DriveInfo d in DriveInfo.GetDrives())
        {
            if (d.DriveType != DriveType.Fixed || !d.IsReady) continue;
            if (d.Name.StartsWith("C") && d.AvailableFreeSpace > total + (5L << 30)) return @"C:\ReelsStudio";
            if (d.AvailableFreeSpace > espaco) { espaco = d.AvailableFreeSpace; melhor = d.Name.Substring(0, 1); }
        }
        return melhor + @":\ReelsStudio";
    }
}
