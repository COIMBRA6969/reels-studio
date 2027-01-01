"""As miniaturas da barra do "Cortar vídeo": poucos quadros, bem pequenos, lidos uma vez em segundo plano."""
from __future__ import annotations

from queue import Empty, Queue
import subprocess
from threading import Event, Thread

from PIL import Image, ImageTk

import reels_cut_extra as extra
import reels_cut_join as join

HIGH = 40  # altura em pontos
MOST, LIGHT = 48, 16  # quadros por vídeo; menos em computador fraco


def moments(seconds: float, amount: int) -> list[float]:
    """Os momentos, com os mais espalhados primeiro: a barra inteira aparece logo e depois vai ficando detalhada."""
    amount = min(amount, max(4, int(seconds * 2)))
    order, step = [], amount
    while step >= 1:
        order += [index for index in range(0, amount, step) if index not in order]
        step //= 2
    return [(index + .5) * seconds / amount for index in order]


class Strip:
    def __init__(self, encoder, sources, seconds: float, high: int, few: bool):
        self.found: list[tuple[float, Image.Image]] = []
        self.pictures: dict = {}
        self.gone, self.ready = Event(), Queue()
        self.high = high
        Thread(target=self._read, args=(encoder, list(sources), moments(seconds, LIGHT if few else MOST)), daemon=True).start()

    def _read(self, encoder, sources, wanted) -> None:
        # Vídeo comprido: só o quadro-chave mais perto, que sai quase de graça.
        quick = ["-skip_frame", "nokey", "-noaccurate_seek"] if sources[-1].offset + sources[-1].seconds > 120 else []
        for moment in wanted:
            if self.gone.is_set():
                return
            index, inside = join.locate(sources, moment)
            command = [encoder, "-v", "error", "-nostdin", "-threads", "1", *quick, "-ss", f"{max(0, inside - .01):.3f}", "-i",
                       sources[index].path, "-map", "0:v:0", "-frames:v", "1", "-an", "-sn", "-vf", f"scale=-2:{self.high // 2 * 2}:flags=fast_bilinear",
                       "-f", "image2pipe", "-c:v", "bmp", "-"]
            try:
                with extra.start(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
                    try:
                        data = process.communicate(timeout=20)[0]
                    except subprocess.TimeoutExpired:
                        process.kill()
                        continue
                if data:
                    import io
                    with Image.open(io.BytesIO(data)) as opened:
                        self.ready.put((moment, opened.convert("RGB")))
            except (OSError, ValueError):
                continue

    def fresh(self) -> bool:
        """Chegou quadro novo? Chamado pela janela."""
        before = len(self.found)
        try:
            while True:
                self.found.append(self.ready.get_nowait())
        except Empty:
            pass
        if len(self.found) == before:
            return False
        self.found.sort(key=lambda item: item[0])
        return True

    def nearest(self, moment: float, wide: int, dim: bool, master):
        """O quadro mais perto deste momento, já no tamanho do quadradinho."""
        if not self.found:
            return None
        at, image = min(self.found, key=lambda item: abs(item[0] - moment))
        key = at, wide, dim
        if key not in self.pictures:
            if len(self.pictures) > 400:
                self.pictures.clear()
            left = max(0, (image.width - wide) // 2)
            part = image.crop((left, 0, min(image.width, left + wide), image.height))
            if part.width < wide:
                whole = Image.new("RGB", (wide, image.height), "#101014")
                whole.paste(part, ((wide - part.width) // 2, 0))
                part = whole
            self.pictures[key] = ImageTk.PhotoImage(part.point(lambda value: value // 4) if dim else part, master=master)
        return self.pictures[key]

    def close(self) -> None:
        self.gone.set()
        self.pictures.clear()
