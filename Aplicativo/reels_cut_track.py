"""Ajudante do "Seguir": roda com o Python que tem o OpenCV.

Recebe quadros cinza pela entrada e devolve [[x, y, perdeu]] (frações do quadro), um por quadro.
Uso: python reels_cut_track.py LARGURA ALTURA X Y LARGURA_DA_AREA ALTURA_DA_AREA
"""
import json
import sys

import cv2
import numpy as np


def best(frame, template, area):
    left, top, right, bottom = area
    part = frame[top:bottom, left:right]
    if part.shape[0] < template.shape[0] or part.shape[1] < template.shape[1]:
        return -1.0, 0, 0
    scores = np.nan_to_num(cv2.matchTemplate(part, template, cv2.TM_CCOEFF_NORMED), nan=-1.0, posinf=-1.0, neginf=-1.0)
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    return float(score), left + x, top + y


def main() -> None:
    cv2.setNumThreads(2)
    wide, high = int(sys.argv[1]), int(sys.argv[2])
    x, y, w, h = (float(value) for value in sys.argv[3:7])
    w, h = max(16, min(wide // 2, round(w * wide))), max(16, min(high // 2, round(h * high)))
    left = min(wide - w, max(0, round(x * wide - w / 2)))
    top = min(high - h, max(0, round(y * high - h / 2)))
    first = recent = None
    found, missed = [], 0
    while True:
        data = sys.stdin.buffer.read(wide * high)
        if len(data) < wide * high:
            break
        frame = np.frombuffer(data, np.uint8).reshape(high, wide)
        lost = False
        if first is None:
            first = recent = frame[top:top + h, left:left + w].copy()
        else:
            reach = max(24, w // 2) * (1 + min(3, missed))
            area = (max(0, left - reach), max(0, top - reach), min(wide, left + w + reach), min(high, top + h + reach))
            score, a, b = max(best(frame, recent, area), best(frame, first, area))
            if score < .55:  # procura de novo no quadro inteiro, com mais exigência
                score, a, b = best(frame, first, (0, 0, wide, high))
                if score < .75:
                    lost = True
            if lost:
                missed += 1
            else:
                left, top, missed = a, b, 0
                if score > .75:
                    recent = frame[top:top + h, left:left + w].copy()
        found.append([round((left + w / 2) / wide, 4), round((top + h / 2) / high, 4), int(lost)])
    print(json.dumps(found))


if __name__ == "__main__":
    main()
