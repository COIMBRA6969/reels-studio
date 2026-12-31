"""Procura vídeos curtos por tema para servirem de referência.

A busca usa os Shorts públicos do YouTube e as páginas públicas de assunto do
Instagram, sem login nem chave. TikTok e Pinterest não mostram a busca sem conta:
o app a abre no navegador e `from_link` lê cada link copiado.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import http.client
import json
from itertools import zip_longest
from pathlib import Path
import re
import subprocess
import tempfile
import time
import unicodedata
from urllib.parse import quote, quote_plus, urlsplit
import urllib.request

POPULAR, RISING = "populares", "em alta"
RECENT_DAYS = 45
MAX_SECONDS = 180
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SAFE = ["--ignore-config", "--no-config-locations", "--no-plugin-dirs", "--no-remote-components", "--no-exec",
        "--no-cookies", "--no-cookies-from-browser", "--no-cache-dir", "--no-warnings", "--quiet", "--ignore-errors",
        "--socket-timeout", "12", "--retries", "1", "--extractor-retries", "1"]
EXTRACTORS = {"Instagram": "Instagram", "TikTok": "TikTok", "YouTube": "youtube", "Facebook": "facebook,facebook:reel",
              "Pinterest": "Pinterest", "X": "twitter"}
# Hashtags and words that say nothing about the subject.
EMPTY_TAGS = re.compile(r"(?:fyp|fy|foryou|foryoupage|parati|paravoce|pravoce|viral\w*|trend\w*|explor\w+|reels?\w*|shorts?|"
                        r"ytshorts?|shortsvideo|shortvideo|tiktok\w*|instagram\w*|insta|instareels?|instagood|youtube\w*|"
                        r"video\w*|foryour\w*|follow\w*|like\w*|capcut|edits?|brasil|brazil|humor|meme\w*|emalta|"
                        r"xyzbca|fypシ\w*|love|explorepage)", re.I)
EMPTY_WORDS = frozenset("""a o e as os um uma uns umas de do da dos das em no na nos nas por pelo pela para pra pro com sem que
 se eu tu ele ela nos voce voces eles elas meu minha seu sua isso isto esse essa este esta esses essas aqui ali la ai ja nao sim mais
 menos muito muita tudo todo toda todos todas quando como onde qual quem porque pois mas ou foi era ser sao estou estao tem ter vai vou
 fazer fez faz so ate ainda tambem bem hoje agora depois antes link bio siga curta comente salve compartilhe marque video videos parte
 the an and or of to in on for with without is are was were be this that these those it its my your his her our you me we they he she
 not no yes so just how what when where who why all more from by at as do does did part follow like comment save share new get
 story stories storie bio link nos nas feed photo post reel reels short shorts instagram tiktok youtube facebook pinterest twitter views reactions""".split())


class DiscoverError(RuntimeError):
    pass


# Nicho: palavras da busca e hashtags usadas para achar vídeos sem a pessoa escrever um tema.
# Grupos na ordem da tela; em cada nicho, o que pesquisar e as hashtags do Instagram.
NICHE_GROUPS = {
    "Humor": {
        "Humor": ("humor brasileiro", ("humorbrasileiro", "comedia")),
        "Memes": ("memes brasileiros", ("memesbrasil", "memesbr")),
        "Pegadinhas": ("pegadinha engraçada", ("pegadinha", "trollagem")),
        "Piadas": ("piadas engraçadas", ("piadas", "piada")),
        "Stand-up": ("stand up comedy brasil", ("standupcomedy", "standupbrasil")),
        "Animais engraçados": ("animais engraçados", ("animaisengracados", "petsengracados")),
        "Dublagem": ("dublagem engraçada", ("dublagem", "dublagemengracada")),
        "CLT e trabalho": ("humor clt trabalho", ("clt", "vidadeclt")),
    },
    "Amor e frases": {
        "Relacionamento": ("humor de casal", ("casal", "casaldivertido")),
        "Indiretas": ("indiretas pra ele", ("indiretas", "solteira")),
        "Solteira": ("frases de solteira", ("solteira", "solteiras")),
        "Namoro": ("namorados casal apaixonado", ("namorados", "casalapaixonado")),
        "Término": ("superação término", ("superacao", "termino")),
        "Amizade": ("melhores amigas", ("amizade", "melhoresamigas")),
        "Frases": ("frases do dia", ("frases", "frasesdodia")),
        "Poesia": ("poesia poema", ("poesia", "poema")),
        "Motivação": ("motivação reflexão", ("motivacao", "reflexao")),
        "Fé": ("fé em deus", ("fe", "deus")),
    },
    "Mais 18": {
        "Sensual": ("ensaio sensual feminino", ("ensaiofeminino", "ensaiosensual")),
        "Duplo sentido": ("piada duplo sentido", ("duplosentido", "humoradulto")),
        "Paquera": ("cantadas paquera", ("cantadas", "paquera")),
        "Lingerie": ("lingerie", ("lingerie", "modaintima")),
        "Biquíni": ("biquíni moda praia", ("biquini", "modapraia")),
        "Pole dance": ("pole dance", ("poledance", "poledancebrasil")),
        "Ensaio masculino": ("ensaio masculino modelo", ("ensaiomasculino", "modelomasculino")),
        "Vida a dois": ("sexualidade casal dicas", ("sexualidade", "vidaadois")),
        "Humor adulto": ("humor adulto", ("humoradulto", "humor18")),
    },
    "Beleza e estilo": {
        "Beleza": ("maquiagem beleza", ("maquiagem", "skincare")),
        "Barbearia": ("barbearia corte masculino", ("barbearia", "barbeiro")),
        "Cabelo": ("cabelo cacheado", ("cabelo", "cabelocacheado")),
        "Cílios e sobrancelha": ("sobrancelha cílios", ("sobrancelhas", "extensaodecilios")),
        "Joias e acessórios": ("joias acessórios", ("joias", "semijoias")),
        "Moda": ("moda look", ("moda", "lookdodia")),
        "Moda masculina": ("moda masculina", ("modamasculina", "estilomasculino")),
        "Perfumes": ("perfumes", ("perfumes", "perfumaria")),
        "Pele": ("cuidados com a pele", ("skincare", "cuidadoscomapele")),
        "Tatuagem": ("tatuagem", ("tatuagem", "tattoo")),
        "Tênis": ("tênis sneakers", ("sneakers", "tenis")),
        "Unhas": ("unhas decoradas", ("unhas", "nailart")),
    },
    "Comida e bebida": {
        "Receitas": ("receita fácil", ("receitas", "receitafacil")),
        "Bolos e doces": ("bolo confeitaria", ("confeitaria", "bolos")),
        "Café": ("café barista", ("cafe", "barista")),
        "Churrasco": ("churrasco", ("churrasco", "carne")),
        "Drinks": ("drinks bebidas", ("drinks", "coquetelaria")),
        "Hambúrguer": ("hambúrguer artesanal", ("hamburguer", "hamburguerartesanal")),
        "Marmita": ("marmita fitness", ("marmita", "marmitafit")),
        "Restaurantes": ("restaurante onde comer", ("ondecomer", "restaurante")),
        "Vegano": ("receita vegana", ("vegano", "receitasveganas")),
    },
    "Corpo e saúde": {
        "Fitness": ("treino academia", ("treino", "academia")),
        "Corrida": ("corrida de rua", ("corridaderua", "corrida")),
        "Dieta": ("emagrecimento dieta", ("emagrecimento", "dieta")),
        "Enfermagem": ("enfermagem", ("enfermagem", "enfermeira")),
        "Mente": ("psicologia ansiedade", ("psicologia", "saudemental")),
        "Odontologia": ("dentista odontologia", ("odontologia", "dentista")),
        "Saúde": ("dicas de saúde", ("saude", "vidasaudavel")),
        "Yoga": ("yoga meditação", ("yoga", "meditacao")),
    },
    "Casa e família": {
        "Casa": ("organização casa", ("organizacao", "decoracao")),
        "Bebês": ("bebê fofo", ("bebe", "bebefofo")),
        "Casamento": ("casamento noiva", ("casamento", "noiva")),
        "Construção": ("construção obra", ("construcaocivil", "obra")),
        "Família": ("mãe e filho", ("maternidade", "maedemenino")),
        "Gravidez": ("gravidez gestante", ("gravidez", "gestante")),
        "Imóveis": ("casa imóveis", ("imoveis", "corretordeimoveis")),
        "Limpeza": ("limpeza da casa", ("limpeza", "faxina")),
        "Marcenaria": ("marcenaria móveis", ("marcenaria", "marceneiro")),
        "Pets": ("cachorro gato", ("cachorro", "pets")),
        "Plantas": ("plantas jardinagem", ("plantas", "jardinagem")),
        "Rotina": ("minha rotina", ("rotina", "vlog")),
    },
    "Lazer": {
        "Animes": ("anime", ("anime", "animebrasil")),
        "Dança": ("dança coreografia", ("danca", "coreografia")),
        "Famosos": ("famosos fofoca", ("famosos", "fofoca")),
        "Festa": ("festa balada", ("festa", "balada")),
        "Filmes e séries": ("filmes e séries", ("filmes", "series")),
        "Funk": ("funk brasil", ("funk", "funkbrasil")),
        "Games": ("games jogos", ("games", "gameplaybrasil")),
        "K-pop e doramas": ("kpop dorama", ("dorama", "bts")),
        "Livros": ("livros leitura", ("livros", "booktokbrasil")),
        "Música": ("música brasil", ("musica", "musicabrasileira")),
        "Novelas": ("novela cenas", ("novelas", "novela")),
        "Pagode e samba": ("pagode samba", ("pagode", "samba")),
        "Praia": ("praia verão", ("praia", "verao")),
        "Sertanejo": ("sertanejo", ("sertanejo", "musicasertaneja")),
        "Terror": ("histórias de terror", ("terror", "historiasdeterror")),
        "Viagem": ("viagem brasil", ("viagem", "turismo")),
    },
    "Esportes": {
        "Futebol": ("futebol brasil", ("futebol", "brasileirao")),
        "Artes marciais": ("jiu jitsu luta", ("jiujitsu", "mma")),
        "Basquete": ("basquete", ("basquete", "nba")),
        "Ciclismo": ("ciclismo bike", ("ciclismo", "mtb")),
        "Pesca": ("pescaria pesca", ("pescaria", "pesca")),
        "Skate": ("skate", ("skate", "skatebrasil")),
        "Surfe": ("surf", ("surf", "surfbrasil")),
        "Vôlei": ("vôlei", ("volei", "voleibol")),
    },
    "Motores e campo": {
        "Carros": ("carros brasil", ("carros", "carrosbrasil")),
        "Motos": ("motos brasil", ("motos", "grau")),
        "Caminhões": ("caminhão caminhoneiro", ("caminhao", "caminhoneiro")),
        "Mecânica": ("mecânica automotiva", ("mecanica", "mecanicaautomotiva")),
        "Som automotivo": ("som automotivo", ("somautomotivo", "paredao")),
        "Cavalos": ("cavalos vaquejada", ("cavalos", "vaquejada")),
        "Natureza": ("natureza animais", ("natureza", "animais")),
        "Roça": ("vida no campo", ("agro", "roca")),
    },
    "Dinheiro e estudo": {
        "Finanças": ("dinheiro finanças", ("financas", "educacaofinanceira")),
        "Negócios": ("empreendedorismo negócios", ("empreendedorismo", "negocios")),
        "Marketing": ("marketing digital", ("marketingdigital", "marketing")),
        "Vendas": ("dicas de vendas", ("vendas", "vendasonline")),
        "Renda extra": ("renda extra", ("rendaextra", "trabalheemcasa")),
        "Achadinhos": ("achadinhos", ("achadinhos", "achadinhosshopee")),
        "Concursos": ("concurso público", ("concursopublico", "concurseiros")),
        "Direito": ("direito advogado", ("direito", "advocacia")),
        "Estudos": ("dicas de estudo", ("estudos", "enem")),
        "Inglês": ("aprender inglês", ("ingles", "aprenderingles")),
        "Professores": ("professora sala de aula", ("professora", "educacaoinfantil")),
        "Tecnologia": ("tecnologia celular", ("tecnologia", "celular")),
        "Inteligência artificial": ("inteligência artificial", ("inteligenciaartificial", "ia")),
    },
    "Curiosidades e arte": {
        "Curiosidades": ("curiosidades", ("curiosidades", "vocesabia")),
        "Arte": ("desenho arte", ("desenho", "arte")),
        "Artesanato": ("artesanato", ("artesanato", "feitoamao")),
        "Astrologia": ("signos astrologia", ("signos", "astrologia")),
        "Ciência": ("ciência espaço", ("ciencia", "astronomia")),
        "Crimes reais": ("casos criminais", ("crimesreais", "truecrime")),
        "Crochê": ("crochê", ("croche", "crochet")),
        "Faça você mesmo": ("faça você mesmo", ("diy", "facavocemesmo")),
        "Fotografia": ("fotografia dicas", ("fotografia", "fotografo")),
        "História": ("história do brasil", ("historia", "historiadobrasil")),
        "Mistérios": ("mistérios", ("misterios", "misterio")),
        "Satisfatório": ("vídeo satisfatório", ("asmrbrasil", "satisfying")),
    },
}
NICHES = {name: search for group in NICHE_GROUPS.values() for name, search in group.items()}


@dataclass
class Found:
    code: str
    title: str
    channel: str
    views: int
    days: int
    seconds: float
    picture: bytes | None = None
    about: str = ""  # plain title, tags and description, to check the subject
    service: str = "YouTube"
    address: str = ""
    likes: int = 0
    tags: tuple = ()  # hashtags publicadas com o vídeo
    cover: str = ""  # endereço da capa, quando ainda não foi baixada

    @property
    def link(self) -> str:
        return self.address or f"https://www.youtube.com/shorts/{self.code}"

    @property
    def facts(self) -> str:
        """Numbers the site really published; Instagram hides views and shows likes."""
        parts = [f"{views_text(self.views)} visualizações" if self.views or self.service == "YouTube" else
                 f"{views_text(self.likes)} curtidas" if self.likes else ""]
        parts += [age_text(self.days) if self.days >= 0 else "", f"{round(self.seconds)} s" if self.seconds else ""]
        return " · ".join(part for part in parts if part)

    @property
    def score(self) -> str:
        return views_text(self.views) if self.views else f"{views_text(self.likes)} curtidas" if self.likes else ""

    @property
    def origin(self) -> str:
        return " · ".join(part for part in (self.channel, age_text(self.days) if self.days >= 0 else "") if part)

    @property
    def pace(self) -> float:
        """Average views per day since publication."""
        return self.views / max(self.days, 1)


def browser_links(theme: str) -> dict[str, str]:
    """Search pages to open when the person asks for them; nothing is read from there."""
    theme = _theme(theme)
    return {"TikTok": f"https://www.tiktok.com/search/video?q={quote_plus(theme)}",
            "Instagram": f"https://www.instagram.com/explore/search/keyword/?q={quote_plus(theme)}",
            "Pinterest": f"https://www.pinterest.com/search/videos/?q={quote_plus(theme)}"}


def views_text(value: float) -> str:
    for size, name in ((1_000_000, " mi"), (1000, " mil")):
        if value >= size:
            return f"{value / size:.1f}".rstrip("0").rstrip(".").replace(".", ",") + name if value < 10 * size \
                else f"{value / size:.0f}{name}"
    return f"{value:.0f}"


def age_text(days: int) -> str:
    if days < 1:
        return "hoje"
    for size, one, many in ((365, "ano", "anos"), (30, "mês", "meses"), (1, "dia", "dias")):
        if days >= size:
            return f"há {days // size} {one if days // size == 1 else many}"


def _theme(text: str) -> str:
    theme = " ".join(str(text).replace("#", " ").split())
    if not 2 <= len(theme) <= 80:
        raise DiscoverError("Escreva um tema curto, como “receita fácil” ou “treino em casa”.")
    return theme


def _ask(root: Path, arguments, timeout: float, extractors: str = "youtube.*") -> str:
    program = Path(root) / "Ferramentas" / "plugins" / "roteiro" / "yt-dlp.exe"
    if not program.is_file():
        raise DiscoverError("O recurso de busca não está instalado.")
    process = subprocess.Popen([str(program), *SAFE, "--use-extractors", extractors, *arguments], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # The bundled program starts a child of its own; stop both.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, creationflags=NO_WINDOW)
        output, _ = process.communicate()
    return output.decode("utf-8", "replace")


def _codes(root: Path, address: str, amount: int) -> list[str]:
    text = _ask(root, ["--flat-playlist", "--playlist-items", f"1:{amount}", "--print", "%(id)s", "--", address], 30)
    return re.findall(r"^[A-Za-z0-9_-]{11}$", text, re.M)


def _details(root: Path, codes: list[str]) -> list[Found]:
    text = _ask(root, ["--skip-download", "--ignore-no-formats-error", "--print",
                       "%(.{id,title,channel,view_count,timestamp,upload_date,duration,width,height,live_status,tags,description})j", "--",
                       *(f"https://www.youtube.com/watch?v={code}" for code in codes)], 45)
    found = []
    for line in text.splitlines():
        try:
            data = json.loads(line)
            if data.get("live_status") in {"is_live", "is_upcoming"}:
                continue
            wide, tall = data.get("width") or 0, data.get("height") or 0
            seconds = float(data["duration"])
            when = data.get("timestamp") or time.mktime(time.strptime(data["upload_date"], "%Y%m%d"))
            if not 2 <= seconds <= MAX_SECONDS or (wide and wide >= tall):
                continue
            found.append(Found(data["id"], " ".join(str(data["title"]).split())[:140], str(data.get("channel") or ""),
                               int(data.get("view_count") or 0), max(0, int((time.time() - when) / 86400)), seconds,
                               about=_plain(" ".join((str(data["title"]), " ".join(map(str, data.get("tags") or [])),
                                                      str(data.get("description") or "")[:600]))),
                               tags=_hashtags(data["title"], data.get("description") or "",
                                              *("#" + re.sub(r"\s", "", str(tag)) for tag in data.get("tags") or []))))
        except (KeyError, TypeError, ValueError):
            continue
    return found


def _picture(code: str) -> bytes | None:
    for name in ("oardefault.jpg", "hqdefault.jpg"):
        try:
            with urllib.request.urlopen(f"https://i.ytimg.com/vi/{code}/{name}", timeout=8) as reply:
                data = reply.read(2_000_001)
            if len(data) <= 2_000_000 and data.startswith(b"\xff\xd8"):
                return data
        except (OSError, http.client.HTTPException):
            continue
    return None


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def subject(title: str, text: str, author: str = "") -> tuple[str, list[str]]:
    """Search words and useful hashtags taken from a post's own text."""
    whole = unicodedata.normalize("NFC", f"{title}\n{text}"[:4000])
    owner = re.sub(r"[^a-z0-9]", "", _plain(author))
    tags, seen = [], set()
    for tag in re.findall(r"#(\w{3,40})", whole):
        key = _plain(tag)
        if key and key not in seen and key != owner and not EMPTY_TAGS.fullmatch(tag) and not key.isdigit():
            seen.add(key)
            tags.append(tag)
    body = re.sub(r"https?://\S+|[@#]\w+", " ", whole)
    words = []
    for word in re.findall(r"[^\W\d_]{3,24}", body):
        key = _plain(word)
        if key and key not in EMPTY_WORDS and key not in seen and key not in owner:
            seen.add(key)
            words.append(word.lower())
    # Two or more useful hashtags name the subject better than loose words.
    chosen = tags[:3] if len(tags) > 1 else tags + words[:3]
    return " ".join(chosen)[:80].strip(), tags[:3]


def _public_page(address: str) -> str:
    """Página aberta do Instagram, sem conta; vazio quando ele não responde."""
    from reels_links import LinkReferenceError
    from reels_photo_link import PhotoLinkError, _get
    try:
        return _get(address, 12 * 1024 * 1024, accept="text/html", seconds=20).decode("utf-8", "replace")
    except (PhotoLinkError, LinkReferenceError, OSError, http.client.HTTPException):
        return ""


def _instagram_time(media: int) -> float:
    """O número do post do Instagram guarda o momento da publicação."""
    return ((media >> 23) + 1314220021721) / 1000


def _instagram_post(address: str) -> dict:
    """Texto, autor, capa e curtidas que a página do post mostra para quem não tem conta."""
    from html import unescape

    code = re.search(r"/(?:p|reels?|tv)/([\w-]+)", urlsplit(address).path)
    if code is None:
        return {}
    page = _public_page(f"https://www.instagram.com/reel/{code[1]}/")
    meta = {name: unescape(value) for name, value in re.findall(r'<meta property="og:(\w+)" content="([^"]*)"', page)}
    named = re.match(r'(.*?) (?:no|on) Instagram: "(.*)"\s*$', meta.get("title", ""), re.S)
    if named is None or not meta.get("image"):
        return {}
    data = {"id": code[1], "title": "", "uploader": named[1], "description": named[2], "thumbnail": meta["image"]}
    likes = re.match(r"([\d.,]+)([KM]?) likes", meta.get("description", ""))
    if likes:
        data["like_count"] = int(float(likes[1].replace(",", "")) * {"": 1, "K": 1000, "M": 1_000_000}[likes[2]])
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    media = 0
    for letter in code[1][:11]:
        media = media * 64 + letters.index(letter)
    data["timestamp"] = _instagram_time(media)
    return data


def _instagram(theme: str, tags=()) -> list[Found]:
    """Reels das páginas públicas de assunto e de hashtag do Instagram."""
    slug = re.sub(r"[^a-z0-9]+", "-", _plain(theme)).strip("-")
    places = [f"https://www.instagram.com/popular/{slug}/"] if slug else []
    places += [f"https://www.instagram.com/explore/tags/{quote(re.sub(r'[^a-z0-9]', '', _plain(str(tag))))}/"
               for tag in list(tags)[:2] or [theme] if re.search(r"[a-z0-9]", _plain(str(tag)))]
    found, mark = {}, '"xig_logged_out_popular_search_media_info":'
    with ThreadPoolExecutor(3) as pool:
        pages = list(pool.map(_public_page, places))
    for page in pages:
        try:
            edges = json.JSONDecoder().raw_decode(page[page.index(mark) + len(mark):])[0]["edges"]
        except (KeyError, TypeError, ValueError):
            continue
        for edge in edges:
            try:
                node = edge["node"]
                code, text = str(node["code"]), str((node.get("caption") or {}).get("text") or "")
                if not re.fullmatch(r"[\w-]{5,20}", code) or node.get("__typename") != "XIGPolarisVideoMedia":
                    continue
                days = max(0, int((time.time() - _instagram_time(int(node["pk"]))) / 86400))
                item = Found(code, (" ".join(text.split()) or "Reel do Instagram")[:140],
                             str((node.get("user") or {}).get("username") or ""), int(node.get("play_count") or 0), days, 0.0,
                             None, _plain(text), "Instagram", f"https://www.instagram.com/reel/{code}/",
                             tags=_hashtags(text))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            item.cover = str(node.get("display_uri") or "")
            found.setdefault(code, item)
    return list(found.values())


def _fetch_cover(link: str) -> bytes | None:
    """Capa publicada, só dos endereços de imagem conhecidos das redes."""
    cover = urlsplit(link)
    if cover.scheme != "https" or not (cover.hostname or "").endswith(
            (".tiktokcdn.com", ".tiktokcdn-us.com", ".tiktokcdn-eu.com", ".cdninstagram.com", ".fbcdn.net", ".pinimg.com",
             ".ytimg.com", ".twimg.com")):
        return None
    try:
        with urllib.request.urlopen(cover.geturl(), timeout=10) as reply:
            picture = reply.read(4_000_001)
        return picture if len(picture) <= 4_000_000 else None
    except (OSError, http.client.HTTPException):
        return None


def _saved_cover(root: Path, address: str) -> bytes | None:
    """Capa tirada do vídeo quando ele já foi baixado como referência."""
    code = re.search(r"/(?:p|reels?|tv)/([\w-]+)", urlsplit(address).path)
    video = Path(root) / "Referencias" / f"Reel {code[1]}.mp4" if code else None
    program = Path(root) / "Ferramentas" / "ffmpeg" / "ffmpeg.exe"
    if video is None or not video.is_file() or not program.is_file():
        return None
    try:
        return subprocess.run([str(program), "-v", "error", "-nostdin", "-ss", "0.5", "-i", str(video), "-frames:v", "1",
                               "-vf", "scale=540:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-"], capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=15, creationflags=NO_WINDOW).stdout or None
    except (OSError, subprocess.SubprocessError):
        return None


def _place(link: str) -> tuple[str, str]:
    """Rede e endereço limpo de um link aceito."""
    from reels_links import (INSTAGRAM_HOSTS, TIKTOK_HOSTS, LinkReferenceError, _other_service, _resolve_shared,
                             checked_link, link_from_paste)

    try:
        address = _resolve_shared(checked_link(link_from_paste(link)))
    except LinkReferenceError as exc:
        raise DiscoverError(str(exc)) from None
    host = (urlsplit(address).hostname or "").lower()
    service = "Instagram" if host in INSTAGRAM_HOSTS else "TikTok" if host in TIKTOK_HOSTS else _other_service(host)
    if service not in EXTRACTORS:
        raise DiscoverError("Cole o link de um vídeo do Instagram, TikTok, YouTube, Facebook, Pinterest ou X.")
    return service, address


def _open_link(root: Path, link: str, fields: str) -> tuple[str, str, dict]:
    service, address = _place(link)
    text = _ask(root, ["--skip-download", "--no-playlist", "--playlist-items", "1", "--ignore-no-formats-error", "--print",
                       f"%(.{{{fields}}})j", "--", address], 40, EXTRACTORS[service])
    try:
        return service, address, json.loads(text.splitlines()[0])
    except (IndexError, ValueError):
        data = _instagram_post(address) if service == "Instagram" else {}
        if data:
            return service, address, data
        raise DiscoverError(f"Não consegui ler esse link do {service}. Ele pode exigir login. "
                            "Escreva o assunto do vídeo e procure pelo tema.") from None


def from_link(root: Path, link: str) -> Found:
    """One public video copied by the person, with its cover and published numbers."""
    try:
        service, address, data = _open_link(root, link, "id,title,description,uploader,channel,view_count,like_count,"
                                                        "timestamp,upload_date,duration,thumbnail")
    except DiscoverError:
        service, address = _place(link)  # link estranho continua sendo recusado aqui
        data = {}  # o site negou os dados; o link ainda serve como referência
    title, words = str(data.get("title") or ""), " ".join(str(data.get("description") or "").split())
    if re.match(r"(?:Video|Post|Reel) by ", title):
        title = ""  # made up by the site
    days = -1
    try:
        when = data.get("timestamp") or time.mktime(time.strptime(data["upload_date"], "%Y%m%d"))
        days = max(0, int((time.time() - when) / 86400))
    except (KeyError, TypeError, ValueError):
        pass
    picture = _fetch_cover(str(data.get("thumbnail") or ""))
    picture = picture or _saved_cover(root, address)
    return Found(str(data.get("id") or address), (" ".join(title.split()) or words or f"Vídeo do {service}")[:140],
                 str(data.get("uploader") or data.get("channel") or ""), int(data.get("view_count") or 0), days,
                 float(data.get("duration") or 0), picture, "", service, address, max(0, int(data.get("like_count") or 0)))


def _read_post(root: Path, link: str) -> dict:
    """Texto de um post público e o que ele diz do assunto; o tema pode vir fraco ou vazio."""
    service, address, data = _open_link(root, link, "id,title,description,uploader,channel,uploader_id,tags,thumbnail")
    title, words = str(data.get("title") or ""), str(data.get("description") or "")
    if re.match(r"(?:Video|Post|Reel) by ", title) or service == "Facebook" and words:
        title = ""  # made up by the site
    author = str(data.get("uploader") or data.get("channel") or data.get("uploader_id") or "")
    words += "".join(f" #{re.sub(chr(92) + 'W', '', str(tag))}" for tag in (data.get("tags") or [])[:5])
    text = "" if title and words.startswith(title) and "#" not in words else words
    theme, tags = subject(title, text, author)
    return {"theme": theme, "tags": tags, "title": " ".join((title or words).split())[:140], "service": service,
            "code": str(data.get("id") or ""), "text": f"{title} {text}".strip(), "author": author, "address": address,
            "cover": str(data.get("thumbnail") or "")}


def read_link(root: Path, link: str) -> dict:
    """Subject of one public post: {"theme", "tags", "title", "service", "code"...}."""
    post = _read_post(root, link)
    if len(post["theme"]) < 3 or not post["tags"] and len(post["theme"].split()) < 2:  # palavra solta engana
        raise DiscoverError("Esse vídeo não tem texto que mostre o assunto. Escreva o tema com suas palavras.")
    return post


def similar(root: Path, link: str, order: str = POPULAR, report=lambda text: None, *,
            amount: int = 16) -> tuple[str, list[Found]]:
    """Videos about the same subject as a link. Return the words used, so the person can change them."""
    from reels_topic import Clue, understand

    report("Lendo o assunto do link…")
    post = _read_post(root, link)
    if len(post["tags"]) > 1:
        clue = Clue(tags=tuple(post["tags"]), code=post["code"])
    else:  # legenda curta: a capa mostra o assunto melhor que palavras soltas
        picture = _fetch_cover(post["cover"]) or _saved_cover(root, post["address"])
        if picture is None:
            read_link(root, link)  # explica à pessoa quando nem o texto serve
            clue = Clue(detail=post["theme"], tags=tuple(post["tags"]), code=post["code"])
        else:
            scratch = Path(root) / "Temp"
            scratch.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="capa_", dir=scratch) as folder:
                cover = Path(folder) / "capa.jpg"
                cover.write_bytes(picture)
                clue = understand(root, cover, report, post=post["text"] or " ", author=post["author"], code=post["code"])
    return by_clue(root, clue, order, report, amount=amount)


def _same_phrase(root: Path, phrase: str) -> list[Found]:
    """Vídeos cujo texto repete a frase inteira da tela."""
    key = " ".join(re.findall(r"[a-z0-9]+", _plain(phrase)))
    if len(key.split()) < 4:  # frase curta aparece em vídeo de qualquer assunto
        return []
    codes = _codes(root, "https://www.youtube.com/results?search_query=" + quote_plus(f'"{phrase}" #shorts')
                   + "&sp=EgQQARgB", 14)
    found = [item for item in _details(root, codes) if item.views >= 5000 and key in " ".join(re.findall(r"[a-z0-9]+", item.about))] if codes else []
    found = sorted(found, key=lambda item: -item.views)[:4]
    for item in found:
        item.picture = _picture(item.code)
    return found


def _beside(niche: str, order: str) -> list[Found]:
    """Alguns Reels do segundo nicho; só a página pública do Instagram, que responde em segundos."""
    words, tags = NICHES[niche]
    found = [item for item in _instagram(words, tags) if not _foreign(item)]
    if order == RISING:  # sem novos, ficam os mais vistos; a data aparece no cartão
        found = [item for item in found if item.days <= 200] or found
    found = sorted(found, key=lambda item: -(item.pace if order == RISING else item.views))[:5]
    with ThreadPoolExecutor(5) as pool:
        for item, picture in zip(found, pool.map(lambda item: _fetch_cover(item.cover), found)):
            item.picture = picture
    return found


def by_clue(root: Path, clue, order: str = POPULAR, report=lambda text: None, *, amount: int = 16) -> tuple[str, list[Found]]:
    """Primeiro quem usa a mesma frase, depois o assunto; o nicho garante que sempre haja o que mostrar."""
    niche_words, niche_tags = NICHES.get(clue.niche, ("", ()))
    tries = []
    if len(clue.tags) > 1:
        tries.append((" ".join(clue.tags), clue.tags))
    if clue.detail:
        tries.append((f"{clue.detail} {niche_words.split()[0] if niche_words else ''}".strip()[:80], ()))
    if niche_words:
        tries.append((niche_words, niche_tags))
    if not tries and clue.tags:
        tries.append((clue.tags[0], clue.tags))
    if not tries:
        raise DiscoverError("Não consegui entender o assunto. Escolha um nicho ou escreva o tema.")
    found, used, problem = [], "", None
    with ThreadPoolExecutor(1) as pool:
        same = pool.submit(_same_phrase, root, clue.phrase) if clue.phrase else None
        beside = _beside(clue.second, order) if clue.second in NICHES else []
        for theme, tags in tries:
            try:
                group = search(root, theme, order, report, amount=amount + 1, tags=tags)
            except DiscoverError as error:
                problem = error
                continue
            found += [item for item in group if item.link not in {other.link for other in found}]
            used = used or theme
            if len(found) >= 8:
                break
        first = []
        if same is not None:
            try:
                first = same.result()
            except DiscoverError:
                pass
    if not found and not first:
        raise problem or DiscoverError("Não achei vídeos parecidos. Escolha um nicho ou escreva o tema.")
    # O segundo nicho entra intercalado, para referências diferentes não darem sempre a mesma lista.
    mixed = []
    for index, item in enumerate(_closest(found, clue.tags)):
        mixed.append(item)
        if index % 2 and beside:
            mixed.append(beside.pop(0))
    known = {item.link for item in first}
    rest = list({item.link: item for item in mixed + beside if item.link not in known}.values())
    return used or clue.phrase, [item for item in first + rest if item.code != clue.code][:amount]


def by_niche(root: Path, niche: str, theme: str = "", order: str = RISING, report=lambda text: None) -> list[Found]:
    """Vídeos de um nicho; o tema escrito, quando existe, afina a busca."""
    words, tags = NICHES[niche]
    theme = " ".join(theme.split())
    if len(theme) > 1:
        found = search(root, f"{theme} {words.split()[0]}"[:80], order, report)
    else:
        found = search(root, words, order, report, tags=tags)
    if niche in NICHE_GROUPS["Mais 18"]:  # nesse grupo não entra nada que cite menor de idade
        found = [item for item in found if not _mentions_minor(item)]
    return found


def _mentions_minor(item: Found) -> bool:
    text = _plain(item.title) + " " + item.about + " " + " ".join(map(_plain, item.tags))
    ages = re.findall(r"\b(\d{1,2}) ?(?:anos|aninhos|years?|yo)\b", text)
    return any(int(age) < 18 for age in ages) or bool(re.search(
        r"menor(?:es)? de idade|adolescente|novinh|crianca|menininh|infantil|colegial|estudante|\bteens?\b|\bkids?\b|schoolgirl|underage", text))


def find_niches(text: str) -> list[str]:
    """Nichos cujo nome, busca, hashtag ou grupo combina com o que foi escrito; o nome vem primeiro."""
    key = _plain(text).strip()
    ranked = []
    for group, names in NICHE_GROUPS.items():
        for name, (words, tags) in names.items():
            title = _plain(name)
            place = (0 if title.startswith(key) else 1 if key in title else 2 if key in _plain(words) + " " + " ".join(tags)
                     else 3 if key in _plain(group) else 9)
            if place < 9:
                ranked.append((place, name))
    return [name for _place, name in sorted(ranked, key=lambda item: item[0])]


def _hashtags(*texts) -> tuple:
    """Hashtags que dizem algo do assunto, sem repetir."""
    found = {}
    for tag in re.findall(r"#([^\W_]{3,28})", unicodedata.normalize("NFC", " ".join(map(str, texts)))):
        if not EMPTY_TAGS.fullmatch(tag) and not tag.isdigit():
            found.setdefault(_plain(tag), tag.lower())
    return tuple(tag for key, tag in found.items() if key)


def related_tags(found: list[Found], used: str = "", amount: int = 8) -> list[str]:
    """Hashtags que mais se repetem nos vídeos achados, menos as já pesquisadas."""
    known, count = _plain(used), {}
    for item in found:
        for tag in item.tags[:12]:
            if _plain(tag) not in known.replace(" ", "") and _plain(tag) not in known.split():
                count[tag] = count.get(tag, 0) + 1
    common = sorted(count, key=lambda tag: -count[tag])
    repeated = [tag for tag in common if count[tag] > 1]
    return (repeated if len(repeated) >= 3 else common)[:amount]


def _closest(found: list[Found], tags) -> list[Found]:
    """Primeiro os que têm mais hashtags em comum; no empate fica a ordem da busca."""
    keys = {_plain(str(tag)) for tag in tags}
    return sorted(found, key=lambda item: -len(keys & {_plain(tag) for tag in item.tags}))


def similar_to_file(root: Path, source: Path, order: str = POPULAR, report=lambda text: None) -> tuple[str, list[Found]]:
    """Parecidos com um vídeo ou uma foto do computador."""
    from reels_topic import understand
    return by_clue(root, understand(root, source, report), order, report)


PORTUGUESE = frozenset("nao voce que uma um com para pra quando meu minha ele ela eu da do dos das em no na e mais como esse essa isso".split())
FOREIGN = frozenset("""the and you your my his her this that with when for of to is in at it he she they was i me el los las del con y
 cuando mi tu su una por esto es en se pero muy asi""".split())


def _foreign(item: Found) -> bool:
    """O texto parece estar em outra língua; na dúvida, não."""
    if re.search(r"[¿¡ñ]", item.title.lower()):
        return True
    words = re.findall(r"[a-z]+", re.sub(r"[#@]\w+", " ", _plain(item.title) + " " + item.about[:300]))
    other = sum(word in FOREIGN and word not in PORTUGUESE for word in words)
    return other >= 2 and other > sum(word in PORTUGUESE and word not in FOREIGN for word in words)


def _matches(item: Found, theme: str) -> bool:
    """At least one subject word appears; two when the theme has three or more."""
    keys = [_plain(word) for word in re.findall(r"[^\W_]{3,}", theme)]
    keys = list(dict.fromkeys(key[:-1] if len(key) > 4 and key.endswith("s") else key
                              for key in keys if key and key not in EMPTY_WORDS))
    if not keys:
        return True
    return sum(key in item.about for key in keys) >= (2 if len(keys) >= 3 else 1)


def search(root: Path, theme: str, order: str = POPULAR, report=lambda text: None, *, amount: int = 16,
           tags=()) -> list[Found]:
    """Instagram e YouTube ao mesmo tempo, alternados. Se um falhar, fica o outro."""
    theme = _theme(theme)
    report("Procurando no Instagram e no YouTube…")
    with ThreadPoolExecutor(2) as pool:
        reels = pool.submit(_instagram, theme, tags)
        shorts = pool.submit(_youtube, root, theme, order, tags=tags)
        near = [item for item in reels.result() if _matches(item, theme)
                or any(_plain(str(tag)) in item.about for tag in tags)]
        if order == RISING:
            # A página aberta do Instagram traz poucos posts novos; os de meses atrás completam, depois dos recentes.
            near = sorted((item for item in near if item.days <= 200),
                          key=lambda item: (item.days > RECENT_DAYS, -item.pace))
        else:
            near.sort(key=lambda item: item.views, reverse=True)
        near.sort(key=_foreign)  # em português primeiro, sem mudar a ordem entre eles
        try:
            other = shorts.result()
        except DiscoverError:
            if not near:
                raise
            other = []
    ours = [[item for item in group if not _foreign(item)] for group in (near, other)]
    if len(ours[0]) + len(ours[1]) >= 8:
        near, other = ours
    half = amount // 2
    near = near[:max(half, amount - len(other))]
    with ThreadPoolExecutor(6) as pool:
        for item, picture in zip(near, pool.map(lambda item: _fetch_cover(item.cover), near)):
            item.picture = picture
    other = other[:amount - len(near)]
    return [item for pair in zip_longest(near, other) for item in pair if item is not None]


def _youtube(root: Path, theme: str, order: str = POPULAR, report=lambda text: None, *, amount: int = 12,
             tags=()) -> list[Found]:
    """Return vertical short videos; RISING ranks recent ones by views per day."""
    theme = _theme(theme)
    tag = re.sub(r"[^a-z0-9]", "", _plain(theme))
    query = quote_plus(theme + " #shorts")
    # Protobuf filters used by the site: short videos, optionally from this month.
    recent = f"https://www.youtube.com/results?search_query={query}&sp=EgYIBBABGAE%3D"
    anytime = f"https://www.youtube.com/results?search_query={query}&sp=EgQQARgB"
    places = [recent] if order == RISING else [anytime]
    hashtags = [re.sub(r"[^a-z0-9]", "", _plain(item)) for item in tags][:2] or [tag]
    places += [f"https://www.youtube.com/hashtag/{quote(item)}/shorts" for item in hashtags if item]
    report("Procurando vídeos sobre o tema…")
    with ThreadPoolExecutor(4) as pool:
        lists = list(pool.map(lambda place: _codes(root, place, 20), places))
        codes = list(dict.fromkeys(code for group in zip(*(l + [None] * (20 - len(l)) for l in lists))
                                   for code in group if code))[:32]
        if not codes:
            raise DiscoverError("Não encontrei vídeos sobre esse tema. Confira a internet ou tente outras palavras.")
        report("Conferindo visualizações e datas…")
        groups = [codes[start::4] for start in range(4) if codes[start::4]]
        found = [item for group in pool.map(lambda part: _details(root, part), groups) for item in group]
        if order == RISING:
            fresh = [item for item in found if item.days <= RECENT_DAYS]
            found = sorted(fresh, key=lambda item: item.pace, reverse=True)
        else:
            found.sort(key=lambda item: item.views, reverse=True)
        # Off-subject videos only fill the list when there are too few good ones.
        good = [item for item in found if _matches(item, theme)]
        if tags:
            loose = [item for item in found if item not in good
                     and any(_plain(str(tag)) in item.about for tag in tags)]
            good += loose
        found = sorted(good if len(good) >= 4 else good + [item for item in found if item not in good], key=_foreign)[:amount]
        if not found:
            raise DiscoverError("Não achei vídeos em pé recentes sobre esse tema. Tente “Mais vistos” ou outras palavras.")
        report("Carregando as capas…")
        for item, picture in zip(found, pool.map(lambda item: _picture(item.code), found)):
            item.picture = picture
    return found
