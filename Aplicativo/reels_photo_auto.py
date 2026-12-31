"""Lê a foto e monta uma edição pronta e discreta, para quem não sabe editar.

Recebe o que a IA achou (rostos e recorte da pessoa), mede luz, cor, névoa, ruído, foco e inclinação e devolve
um ``Plan``: ajustes, pontos de luz e a explicação em português. Tudo continua editável nos controles.
No fim confere o próprio resultado e recua se estourou a luz, fechou o preto ou mudou a cor da pele.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from reels_photo_edit import LUMA, Edits, Light, color, shine  # antes do NumPy: limita a memória dele
import numpy as np
from PIL import Image, ImageFilter

STYLES = {"natural": "Natural", "vivo": "Mais vida", "cinema": "Cinema", "suave": "Suave"}
# Filtro e força de cada estilo, por cima da correção.
STYLE_FILTER = {"natural": ("Original", 100), "vivo": ("Vivo", 45), "cinema": ("Cinema", 55), "suave": ("Pêssego", 60)}
NUMBERS = ("exposure", "brightness", "contrast", "saturation", "warmth", "tint", "highlights", "shadows", "haze", "clarity", "noise",
           "sharpness", "vignette")


@dataclass(frozen=True)
class Plan:
    edits: Edits
    notes: tuple[str, ...]  # o que foi feito
    tips: tuple[str, ...]  # o que a pessoa ainda pode fazer
    angle: float = 0.0


def _limit(value: float, low: float, high: float) -> int:
    return int(round(min(max(value, low), high)))


def _grain_level(gray) -> float:
    """Ruído da foto: diferença entre vizinhos nas partes lisas."""
    rough = np.abs(gray[1:-1, 1:-1] * 4 - gray[:-2, 1:-1] - gray[2:, 1:-1] - gray[1:-1, :-2] - gray[1:-1, 2:]) / 4.5
    blocks = rough[:rough.shape[0] // 16 * 16, :rough.shape[1] // 16 * 16].reshape(
        rough.shape[0] // 16, 16, rough.shape[1] // 16, 16).mean((1, 3))
    return float(np.percentile(blocks, 20))


def _patch(pixels, face):
    """Pontos do miolo de um rosto, numa lista."""
    height, width = pixels.shape[:2]
    x, y, wide, tall = face
    rows = slice(min(height - 1, max(0, int((y - tall * .3) * height))), max(1, int((y + tall * .3) * height) + 1))
    columns = slice(min(width - 1, max(0, int((x - wide * .25) * width))), max(1, int((x + wide * .25) * width) + 1))
    return pixels[rows, columns].reshape(-1, 3)


def tilt(image: Image.Image) -> float:
    """Inclinação do horizonte ou das paredes, em graus; 0 quando não há certeza."""
    small = image.convert("L")
    small.thumbnail((500, 500))
    gray = np.asarray(small.filter(ImageFilter.GaussianBlur(1.2)), dtype=np.float64)
    down, right = np.gradient(gray)
    force = np.hypot(right, down)
    angle = np.degrees(np.arctan2(down, right))
    # Direção da borda em relação à vertical ou à horizontal mais próxima.
    off = (angle + 45) % 90 - 45
    strong = (force > np.percentile(force, 90)) & (np.abs(off) < 12)
    if strong.sum() < 400:
        return 0.0
    count, edges = np.histogram(off[strong], bins=96, range=(-12, 12), weights=np.minimum(force[strong], 60))
    count = np.convolve(count, np.ones(5) / 5, "same")
    peak = int(count.argmax())
    found = float((edges[peak] + edges[peak + 1]) / 2)
    # Só vale quando as linhas concordam muito e a inclinação é pequena, de foto torta sem querer.
    if count[peak] < 3.2 * count.mean() or not .8 <= abs(found) <= 7:
        return 0.0
    return found


def read(image: Image.Image, alpha: Image.Image | None, faces) -> Plan:
    small = image.convert("RGB")
    small.thumbnail((640, 640), Image.Resampling.LANCZOS)
    pixels = np.asarray(small, dtype=np.float64) / 255
    level = pixels @ LUMA
    height, width = level.shape
    person = (np.asarray(alpha.resize(small.size, Image.Resampling.BOX), dtype=np.float64) / 255 if alpha is not None
              else np.zeros_like(level))
    share = float(person.mean())
    subject = .02 < share < .92
    notes: list[str] = []
    tips: list[str] = []
    values = dict.fromkeys(NUMBERS, 0)

    low, high = np.percentile(level, (1, 98))
    # Sem nenhuma parte clara, a foto saiu escura da câmera. Noite de verdade tem luzes acesas e não entra aqui.
    if high < .72 and level.std() > .01:
        gain = np.log(.12) / np.log(1 - max(high, .12))
        values["exposure"] = _limit(np.log2(max(1.0, gain)) / 1.7 * 100, 0, 90)
        notes.append("clareei a foto, que estava escura")
    if low > .12:  # nem o preto da foto é escuro: névoa ou lente embaçada
        values["haze"] = _limit((low - .04) / (1 - .35 * low) / .45 * 92, 12, 90)
        notes.append("tirei a névoa")
    if notes:  # mede de novo, já com a correção grossa
        pixels = np.asarray(color(small, Edits(exposure=values["exposure"], haze=values["haze"])), dtype=np.float64) / 255
        level = pixels @ LUMA
    low, dark, middle, bright, high = np.percentile(level, (1, 10, 50, 90, 98))
    seen = float(np.median(level[person > .7])) if subject and (person > .7).sum() > 100 else middle
    # A luz é acertada mais pela pessoa do que pelo fundo. Foto escura de propósito (noite) sobe só um pouco.
    main = .65 * seen + .35 * middle
    night = middle < .15 and not values["exposure"]
    lift = (.43 - main) * (62 if night else 85)
    if abs(lift) > 4:
        values["brightness"] = _limit(lift, -22, 24 if night else 34)
        if not values["exposure"]:
            notes.append("clareei a foto" if lift > 0 else "diminuí o excesso de luz")
    span = bright - dark
    if span < .58 and not (faces and seen < .2):
        values["contrast"] = _limit((.62 - span) * 60, 4, 22)
        notes.append("dei mais contraste")
    if (level < .06).mean() > .10 and high > .6:
        values["shadows"] = _limit((level < .06).mean() * 95, 8, 30)
        notes.append("abri as sombras")
    if (level > .95).mean() > .02:
        values["highlights"] = -_limit(12 + (level > .95).mean() * 160, 12, 40)
        notes.append("segurei as partes claras")

    # Cor: só corrige quando a foto está puxada mesmo, medindo os tons quase cinza e a pele do rosto.
    spread = pixels.max(-1) - pixels.min(-1)
    usable = (level > .12) & (level < .92)
    pale = usable & (spread < .22 * level)
    skin = [np.median(_patch(pixels, face), axis=0) for face in faces[:3]]
    cold = [red / max(blue, .02) for red, _green, blue in skin if red + blue > .1]
    if cold and np.median(cold) < 1.12:  # pele de qualquer tom tem mais vermelho que azul
        values["warmth"] = _limit((1.32 - np.median(cold)) * 70, 10, 34)
        notes.append("tirei o tom azulado")
    elif pale.mean() > .06:
        red, green, blue = (float(np.median(pixels[..., channel][pale])) for channel in range(3))
        gray = (red + green + blue) / 3
        warm, pink = (red - blue) / max(gray, .05), ((red + blue) / 2 - green) / max(gray, .05)
        if (warm < -.09 and not cold) or warm > .17:
            values["warmth"] = _limit(-(warm - .04) * 75, -26, 24)
            notes.append("tirei o tom azulado" if warm < 0 else "tirei o amarelado")
        if abs(pink) > (.08 if cold else .055):
            values["tint"] = _limit(-pink * 170, -22, 22)
            notes.append("tirei o esverdeado" if pink < 0 else "tirei o rosado")
    lively = float(np.mean(spread[usable])) if usable.any() else .3
    colorless = float(np.percentile(spread, 97)) < .06
    if colorless:  # foto preto e branco: não inventa cor
        values["warmth"] = values["tint"] = 0
        notes = [note for note in notes if not note.startswith(("tirei o tom", "tirei o amar", "tirei o esv", "tirei o ros"))]
    elif lively < .24:
        values["saturation"] = _limit((.26 - lively) * 95, 4, 11 if faces else 18)
        notes.append("reforcei as cores")

    # Detalhe, medido no tamanho real.
    centre = image.convert("L")
    cut = min(900, *centre.size)
    left, top = (centre.width - cut) // 2, (centre.height - cut) // 2
    noise = _grain_level(np.asarray(centre.crop((left, top, left + cut, top + cut)), dtype=np.float64) / 255)
    if noise > .011:
        values["noise"] = _limit((noise - .007) * 3600, 12, 60)
        notes.append("limpei o granulado")
    else:
        values["sharpness"] = 14 if faces else 20
        values["clarity"] = 6 if faces else 16
    if max(image.size) < 1300:
        tips.append("A foto é pequena: use “2x maior” para ganhar qualidade.")

    lights: list[Light] = []
    for x, y, wide, tall in sorted(faces, key=lambda face: -face[2] * face[3])[:3]:
        face = float(np.median(_patch(pixels, (x, y, wide, tall)) @ LUMA))
        # Compara com a luz da própria cena; o tom de pele de cada um é respeitado.
        gap = max(0.0, np.percentile(level, 70) - face)
        power = 0 if face > .68 else _limit(10 + gap * 60, 10, 32)
        if power:
            reach = max(wide * width, tall * height) / max(width, height)
            lights.append(Light(round(x, 4), round(y, 4), round(min(.5, max(.05, reach * 1.15)), 4), power, 0, "pessoa"
                                if subject else "tudo"))
    if lights:
        notes.append("iluminei o rosto" if len(lights) == 1 else "iluminei os rostos")
    if subject:
        rows, columns = np.where(person > .5)
        if len(rows):
            behind = level[person < .3]
            if not faces and seen < .5:
                centre_x, centre_y = float(columns.mean()) / width, float(rows.mean()) / height
                reach = max(np.ptp(columns), np.ptp(rows)) / max(width, height) * .6
                lights.append(Light(round(centre_x, 4), round(centre_y, 4), round(max(.08, reach), 4), 14, 0, "pessoa"))
                notes.append("destaquei o assunto principal")
            if len(behind) > 200 and share > .04:
                excess = float(np.median(behind)) - seen
                lights.append(Light(.5, .5, 1.6, -_limit(9 + excess * 55, 8, 30), 0, "fundo"))
                notes.append("escureci um pouco o fundo para a pessoa aparecer mais" if faces
                             else "escureci um pouco o fundo")
    elif not faces:
        values["vignette"] = 10
    angle = tilt(image)
    if angle:
        notes.append("endireitei a foto")
    edits = Edits(**values, lights=tuple(lights))
    edits = _careful(small, alpha, faces, edits)
    return Plan(edits, tuple(notes) or ("a foto já estava boa; só dei um toque leve",), tuple(tips), angle)


def scaled(edits: Edits, power: float) -> Edits:
    """A mesma edição, mais fraca ou mais forte."""
    values = {name: round(getattr(edits, name) * power) for name in NUMBERS}
    values = {name: min(100, max(-100, value)) for name, value in values.items()}
    return replace(edits, **values, lights=tuple(replace(light, power=min(100, max(-100, round(light.power * power))))
                                                 for light in edits.lights))


def _careful(small: Image.Image, alpha, faces, edits: Edits) -> Edits:
    """Confere o resultado como quem olha a foto pronta e recua até ficar natural."""
    mask = alpha.resize(small.size, Image.Resampling.BOX) if alpha is not None else None
    before = np.asarray(small, dtype=np.float64) / 255
    old = before @ LUMA
    for _ in range(7):
        after = np.asarray(color(shine(small, edits.lights, mask), replace(edits, noise=0)), dtype=np.float64) / 255
        new = after @ LUMA
        fine = ((new > .985).mean() - (old > .985).mean() < .012 and (new < .012).mean() - (old < .012).mean() < .03
                and (edits.exposure or edits.haze or abs(new.mean() - old.mean()) < .17))
        for face in faces[:3]:
            first, second = (np.median(_patch(item, face), axis=0) for item in (before, after))
            if first.sum() and second.sum():
                # A proporção entre R, G e B é a cor da pele, sem contar a luz.
                fine = fine and np.abs(first / first.sum() - second / second.sum()).max() < (.075 if abs(edits.warmth) + edits.haze > 8 else .035)
                fine = fine and second @ LUMA < max(.74, first @ LUMA + .02)
        if fine:
            break
        edits = scaled(edits, .75)
    return edits


def styled(plan: Plan, style: str, power: int) -> Edits:
    """A edição final para o estilo e a força escolhidos (100 = como a IA sugeriu)."""
    name, strength = STYLE_FILTER[style]
    edits = scaled(plan.edits, power / 100)
    return replace(edits, filter=name, strength=min(100, round(strength * power / 100)) if name != "Original" else 100)
