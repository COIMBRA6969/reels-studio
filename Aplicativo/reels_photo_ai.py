"""IA local para fotos: aumentar a qualidade, separar do fundo, achar rostos e apagar manchas.

No aplicativo: ``Helper(root).enhance(foto, vezes)`` e ``.cutout(foto)``. O trabalho roda num processo
separado, com o Python de ``Ferramentas/plugins/audio`` (é o que já tem onnxruntime e scipy), chamando
este mesmo arquivo. Rostos e manchas usam o de ``plugins/subject`` (mediapipe e OpenCV). Nada é baixado nem enviado.

Modelos em ``Modelos/foto``:
  BiRefNet_lite.onnx          MIT    huggingface.co/onnx-community/BiRefNet_lite-ONNX (onnx/model.onnx)
  realesr-general-x4v3.onnx   BSD-3  huggingface.co/CoderViking/realesr-general-x4v3-onnx
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Lock, Timer

CUTOUT, QUALITY = "foto/BiRefNet_lite.onnx", "foto/realesr-general-x4v3.onnx"
FACES = "blaze_face_short_range.tflite"
MAX_EDGE = 4096


def free_memory() -> float:
    """Memória livre do computador, em GB."""
    if os.name != "nt":
        return 99.0
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong), *((name, ctypes.c_ulonglong) for name in (
            "total", "free", "page_total", "page_free", "virtual_total", "virtual_free", "extended"))]

    status = Status(size=ctypes.sizeof(Status))
    return status.free / 1e9 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else 99.0


class PhotoAIError(RuntimeError):
    """Mensagem pronta para mostrar à pessoa."""


class Helper:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.lock, self.process, self.cancelled = Lock(), None, False
        self.found: list[tuple[float, ...]] = []

    def python(self, plugin: str) -> Path:
        return self.root / "Ferramentas" / "plugins" / plugin / "Scripts" / "python.exe"

    def cancel(self) -> None:
        with self.lock:
            self.cancelled = True
            if self.process is not None:
                self.process.kill()

    def _run(self, kind: str, model: str, image, limit: int, progress, *extra, plugin: str = "audio"):
        from PIL import Image
        model, python = self.root / "Modelos" / model, self.python(plugin)
        if not model.is_file() or not python.is_file():
            raise PhotoAIError("A IA de fotos não está instalada. Instale o Reels Studio de novo.")
        scratch = self.root / "Temp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="foto_ia_", dir=scratch) as work:
            source, result, log = Path(work) / "entrada.png", Path(work) / "saida.png", Path(work) / "erro.txt"
            image.save(source, compress_level=1)
            environment = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            with log.open("wb") as errors:
                with self.lock:
                    if self.cancelled:
                        raise PhotoAIError("Cancelado.")
                    process = self.process = subprocess.Popen(
                        [str(python), "-B", str(Path(__file__).resolve()), kind,
                         str(model), str(source), str(result), *map(str, extra)],
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors, text=True, encoding="utf-8",
                        env=environment, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
                late = Timer(limit, process.kill)
                late.start()
                try:
                    for line in process.stdout:
                        name, _, value = line.partition(" ")
                        if name == "progresso":
                            progress(float(value))
                        elif name == "rosto":
                            self.found.append(tuple(map(float, value.split())))
                    code = process.wait()
                finally:
                    late.cancel()
                    process.stdout.close()
                    with self.lock:
                        self.process = None
            if self.cancelled:
                raise PhotoAIError("Cancelado.")
            if code or not result.is_file():
                detail = log.read_text(encoding="utf-8", errors="replace")[-1500:]
                raise PhotoAIError("A IA não conseguiu terminar esta foto. Feche outros programas pesados e tente de novo."
                                   ) from RuntimeError(f"código {code}: {detail}")
            with Image.open(result) as made:
                made.load()
                return made

    def enhance(self, image, times: int, progress=lambda value: None):
        """A mesma foto, mais nítida e `times` vezes maior (até 4096 px no lado maior)."""
        return self._run("qualidade", QUALITY, image, 1500, progress, times).convert("RGB")

    def cutout(self, image, progress=lambda value: None):
        """(recorte RGBA do mesmo tamanho, mapa L das dúvidas).

        A IA olha a foto inteira e depois só a pessoa, de perto. Onde as duas olhadas discordam, a de perto
        vale e a parte fica numerada no mapa (1, 2…; 0 = sem dúvida) para a pessoa conferir.
        """
        made = self._run("fundo", CUTOUT, image, 900, progress)
        if made.mode != "RGBA" or made.height != 2 * image.height:
            raise PhotoAIError("A IA devolveu um recorte inválido. Tente de novo.")
        return (made.crop((0, 0, image.width, image.height)),
                made.crop((0, image.height, image.width, 2 * image.height)).getchannel("R"))

    def faces(self, image) -> list[tuple[float, float, float, float]]:
        """Rostos achados: (x, y, largura, altura) em frações da foto; x e y são o centro."""
        self.found = []
        self._run("rostos", FACES, image, 60, lambda value: None, plugin="subject")
        return self.found

    def heal(self, image, mask):
        """Apaga o que está marcado na máscara, completando com o que há em volta. Bom para coisas pequenas."""
        from PIL import Image
        joined = image.convert("RGB")
        joined.putalpha(Image.eval(mask.convert("L"), lambda value: 255 - value))
        return self._run("manchas", FACES, joined, 120, lambda value: None, plugin="subject").convert("RGB")


# ------------------------------------------------- processo separado
def _session(model: str):
    import onnxruntime
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = max(1, (os.cpu_count() or 4) // 2)
    options.log_severity_level = 3
    options.enable_cpu_mem_arena = options.enable_mem_pattern = False  # sem isto falta memória na segunda olhada
    return onnxruntime.InferenceSession(model, options, providers=["CPUExecutionProvider"])


def _tell(value: float) -> None:
    print(f"progresso {value:.4f}", flush=True)


def _quality(model: str, source: str, target: str, times: int) -> None:
    import numpy as np
    from PIL import Image
    image = Image.open(source).convert("RGB")
    width, height = image.size
    scale = min(times, MAX_EDGE / max(width, height))
    size = round(width * scale), round(height * scale)
    session = _session(model)
    name = session.get_inputs()[0].name
    pixels = np.asarray(image).transpose(2, 0, 1)
    # Azulejos com sobra em volta: a emenda não aparece e a memória não estoura.
    tile, border = 256, 16
    padded = np.pad(pixels, ((0, 0), (border, border), (border, border)), mode="reflect")
    spots = [(top, left) for top in range(0, height, tile) for left in range(0, width, tile)]
    sharp = Image.new("RGB", size)
    across, down = size[0] / width, size[1] / height
    for number, (top, left) in enumerate(spots, start=1):
        tall, wide = min(tile, height - top), min(tile, width - left)
        piece = padded[:, top:top + tall + 2 * border, left:left + wide + 2 * border][None].astype(np.float32) / 255
        made = session.run(None, {name: piece})[0][0]
        made = Image.fromarray((np.clip(made, 0, 1) * 255 + .5).astype(np.uint8).transpose(1, 2, 0))
        # Cada pedaço já vai para o tamanho final: a foto inteira em 4x não cabe em PC com pouca memória.
        x, y, x2, y2 = (round(value) for value in (left * across, top * down, (left + wide) * across, (top + tall) * down))
        if x2 > x and y2 > y:
            box = ((x / across - left + border) * 4, (y / down - top + border) * 4,
                   (x2 / across - left + border) * 4, (y2 / down - top + border) * 4)
            sharp.paste(made.resize((x2 - x, y2 - y), Image.Resampling.LANCZOS, box=box), (x, y))
        _tell(number / len(spots) * .95)
    # Um pouco da foto original devolve a textura da pele e evita cara de plástico.
    Image.blend(sharp, image.resize(size, Image.Resampling.LANCZOS), .35).save(target, compress_level=1)


def _cutout(model: str, source: str, target: str) -> None:
    import numpy as np
    from PIL import Image
    from scipy.ndimage import binary_dilation, binary_opening, label, uniform_filter
    image = Image.open(source).convert("RGB")
    session = _session(model)

    def look(part):
        small = np.asarray(part.resize((1024, 1024), Image.Resampling.BILINEAR), dtype=np.float32) / 255
        small = (small - np.float32([.485, .456, .406])) / np.float32([.229, .224, .225])
        mask = session.run(None, {session.get_inputs()[0].name: small.transpose(2, 0, 1)[None]})[-1].squeeze()
        mask = 1 / (1 + np.exp(-np.clip(mask, -30, 30)))
        return np.asarray(Image.fromarray(mask.astype(np.float32)).resize(part.size, Image.Resampling.BICUBIC))

    _tell(.08)
    width, height = image.size
    alpha = whole = look(image)
    _tell(.5)
    doubts = np.zeros((height, width), dtype=np.uint8)
    rows, columns = np.where(whole > .5)
    if len(rows) > 200:
        gap = round(.06 * max(width, height))
        box = (max(0, columns.min() - gap), max(0, rows.min() - gap),
               min(width, columns.max() + gap + 1), min(height, rows.max() + gap + 1))
        alpha = np.zeros_like(whole)
        alpha[box[1]:box[3], box[0]:box[2]] = look(image.crop(box))
        # A olhada de perto não vê o que ficou fora do recorte: ali vale a primeira.
        outside = np.ones_like(whole, dtype=bool)
        outside[box[1]:box[3], box[0]:box[2]] = False
        alpha[outside] = whole[outside]
        thick = max(2, max(width, height) // 400)  # diferença fina é só contorno, não um pedaço
        apart = binary_opening(np.abs((alpha > .5).astype(np.int8) - (whole > .5)) > 0, iterations=thick)
        marks, amount = label(binary_dilation(apart, iterations=thick + 1))
        sizes = np.bincount(marks.ravel())
        order = sorted((n for n in range(1, amount + 1) if sizes[n] > width * height * .0006),
                       key=lambda n: -sizes[n])[:12]
        for number, original in enumerate(order, start=1):
            doubts[marks == original] = number
    _tell(.92)
    del session, whole
    alpha = np.clip((alpha - .04) / .92, 0, 1).astype(np.float32)
    # Tira do contorno a cor do fundo antigo (média local da pessoa e do fundo, em separado).
    # As médias são suaves: calculadas em até 1400 pixels, dão no mesmo e gastam pouca memória.
    shrink = min(1.0, 1400 / max(image.size))
    small = max(1, round(width * shrink)), max(1, round(height * shrink))
    colors = np.asarray(image.resize(small, Image.Resampling.BOX), dtype=np.float32) / 255
    cover = np.asarray(Image.fromarray(alpha).resize(small, Image.Resampling.BOX))
    radius = max(5, max(small) // 60)
    mean = lambda value: uniform_filter(value, size=radius, mode="nearest")
    grow = lambda value: np.asarray(Image.fromarray(value).resize((width, height), Image.Resampling.BILINEAR))
    result = np.empty((height, width, 4), dtype=np.uint8)
    result[..., 3] = alpha * 255 + .5
    edge = alpha <= .995
    share = alpha[edge]
    for channel in range(3):
        inside = grow(mean(colors[..., channel] * cover) / (mean(cover) + 1e-5))[edge]
        outside = grow(mean(colors[..., channel] * (1 - cover)) / (mean(1 - cover) + 1e-5))[edge]
        own = np.asarray(image.getchannel(channel))
        result[..., channel] = own
        clean = np.clip(inside + share * (own[edge] / np.float32(255) - share * inside - (1 - share) * outside), 0, 1)
        result[..., channel][edge] = clean * 255 + .5
    # O mapa das dúvidas vai embaixo, na mesma imagem.
    joined = Image.new("RGBA", (width, height * 2))
    joined.paste(Image.fromarray(result), (0, 0))
    joined.paste(Image.merge("RGBA", [Image.fromarray(doubts)] * 3 + [Image.new("L", image.size, 255)]), (0, height))
    joined.save(target, compress_level=1)


def _faces(model: str, source: str, target: str) -> None:
    import mediapipe
    import numpy as np
    from PIL import Image
    image = Image.open(source).convert("RGB")
    image.thumbnail((1600, 1600))
    tasks = mediapipe.tasks
    # Lido como bytes: o MediaPipe não abre caminho com acento.
    options = tasks.vision.FaceDetectorOptions(
        base_options=tasks.BaseOptions(model_asset_buffer=Path(model).read_bytes()), min_detection_confidence=.7)
    width, height = image.size
    # O modelo só vê rosto grande: procura também em pedaços da foto, para achar rosto de longe.
    windows = [(0, 0, width, height)]
    for part in (.6, .38):
        side = round(max(width, height) * part)
        stops = lambda size: sorted({round(n * max(0, size - side) / max(1, -(-size // (side * 3 // 5)))) for n in
                                     range(max(1, -(-size // (side * 3 // 5))) + 1)})
        windows += [(x, y, min(width, x + side), min(height, y + side)) for y in stops(height) for x in stops(width)]
    found = []
    with tasks.vision.FaceDetector.create_from_options(options) as detector:
        for left, top, right, bottom in windows:
            pixels = np.ascontiguousarray(np.asarray(image.crop((left, top, right, bottom))))
            for item in detector.detect(mediapipe.Image(image_format=mediapipe.ImageFormat.SRGB, data=pixels)).detections:
                box = item.bounding_box
                found.append((item.categories[0].score, left + box.origin_x, top + box.origin_y, box.width, box.height))
    kept = []
    for score, x, y, wide, tall in sorted(found, reverse=True):
        centre = x + wide / 2, y + tall / 2
        if min(wide, tall) >= 24 and all(abs(centre[0] - k[0]) > max(wide, k[2]) * .6 or
                                         abs(centre[1] - k[1]) > max(tall, k[3]) * .6 for k in kept):
            kept.append((*centre, wide, tall))
    for x, y, wide, tall in kept[:8]:
        print(f"rosto {x / width:.5f} {y / height:.5f} {wide / width:.5f} {tall / height:.5f}", flush=True)
    Image.new("L", (1, 1)).save(target)


def _heal(_model: str, source: str, target: str) -> None:
    import cv2
    import numpy as np
    from PIL import Image
    image = np.asarray(Image.open(source).convert("RGBA"))
    mask = (image[..., 3] < 128).astype(np.uint8)
    made = image[..., :3].copy()
    amount, _, boxes, _ = cv2.connectedComponentsWithStats(mask)
    for index in range(1, amount):  # um remendo de cada vez, só com a vizinhança: rápido em foto grande
        x, y, wide, tall, _area = boxes[index]
        gap = max(12, max(wide, tall) // 2)
        place = slice(max(0, y - gap), y + tall + gap), slice(max(0, x - gap), x + wide + gap)
        spot = mask[place]
        shrink = min(1.0, 260 / max(spot.shape))
        part = made[place]
        size = max(8, round(part.shape[1] * shrink)), max(8, round(part.shape[0] * shrink))
        small = cv2.resize(part, size, interpolation=cv2.INTER_AREA)
        hole = (cv2.resize(spot, size, interpolation=cv2.INTER_NEAREST) > 0).astype(np.uint8)
        hole = cv2.dilate(hole, np.ones((3, 3), np.uint8))
        filled = cv2.resize(cv2.inpaint(small, hole, 5, cv2.INPAINT_TELEA), (part.shape[1], part.shape[0]),
                            interpolation=cv2.INTER_CUBIC).astype(np.float32)
        # Devolve o granulado da vizinhança, senão o remendo fica liso demais.
        rough = part.astype(np.float32) - cv2.GaussianBlur(part, (0, 0), 2).astype(np.float32)
        around = cv2.dilate(spot, np.ones((9, 9), np.uint8)) == 0
        power = float(np.median(np.abs(rough[around]))) * 1.2 if around.any() else 0.0
        filled += np.random.default_rng(3).normal(0, power, spot.shape)[..., None].astype(np.float32)
        soft = cv2.GaussianBlur(cv2.dilate(spot, np.ones((3, 3), np.uint8)).astype(np.float32), (0, 0), 1.5)[..., None]
        made[place] = np.clip(part * (1 - soft) + filled * soft, 0, 255).astype(np.uint8)
    Image.fromarray(made).save(target, compress_level=1)


if __name__ == "__main__":
    # A pasta do aplicativo não pode entrar no caminho: ela tem módulos com nomes comuns.
    sys.path[:] = [place for place in sys.path if Path(place or ".").resolve() != Path(__file__).resolve().parent]
    command, model_file, input_file, output_file, *rest = sys.argv[1:]
    if command == "qualidade":
        _quality(model_file, input_file, output_file, int(rest[0]))
    else:
        {"fundo": _cutout, "rostos": _faces, "manchas": _heal}[command](model_file, input_file, output_file)
    _tell(1)
