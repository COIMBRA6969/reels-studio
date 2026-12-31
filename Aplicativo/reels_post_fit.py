"""Onde o vídeo vai ser postado: o tamanho que sai e a parte que os botões do app cobrem.

O motor monta sempre em pé (9:16). Para os outros formatos, o vídeo pronto passa pelo mesmo caminho do
"Cortar vídeo" (cena inteira com o fundo borrado), sem a pessoa precisar pedir.
"""
from __future__ import annotations

import os
from pathlib import Path
import traceback

import reels_formats
import reels_prefs

USUAL = "Instagram: Reels"
# Margens aproximadas (esquerda, cima, direita, baixo) que os botões e textos de cada app cobrem.
ZONES = {"Instagram: Reels": (.05, .11, .14, .22), "TikTok: Vídeo": (.05, .09, .15, .23),
         "YouTube: Shorts": (.05, .09, .15, .22), "Facebook: Reels": (.05, .11, .14, .22),
         "Kwai: Vídeo": (.05, .09, .15, .22), "Instagram: Story": (.05, .13, .05, .16),
         "Facebook: Story": (.05, .13, .05, .16), "WhatsApp: Status": (.05, .11, .05, .14)}


def chosen(root: Path) -> str:
    """A última escolha, guardada; Reels do Instagram para quem nunca escolheu."""
    saved = reels_prefs.get(root, "formato")
    return saved if saved in reels_formats.titles("v") else USUAL


def upright(post) -> bool:
    return post.width * 16 == post.height * 9


def size(title: str, quality: str) -> tuple[int, int]:
    post = reels_formats.POSTS[title]
    if quality == "4k" and upright(post):
        return 2160, 3840
    return post.width, post.height


def fit(root: Path, video: Path, title: str, events) -> str | None:
    """Deixa o vídeo recém-criado no formato escolhido. Devolve o aviso, se houver; o vídeo nunca se perde."""
    post = reels_formats.POSTS.get(title)
    if post is None or upright(post):  # o motor já monta em pé: nada a fazer
        return None
    try:
        import reels_cut

        events.put(("status", f"Deixando no formato {title}…"))
        made = reels_cut.cut(root, video, [(0.0, None)], look=reels_cut.Look(ratio=title, fit="blur"))
        os.replace(made, video)
        return None
    except Exception:
        events.put(("log", traceback.format_exc()))
        return "Não consegui mudar o formato; o vídeo ficou em pé (9:16). Use Preparar para postar."
