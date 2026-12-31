"""Formatos com o nome de onde a pessoa vai postar. Usado na foto e no vídeo.

Os tamanhos são os recomendados pelas redes para subir pelo celular ou computador.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Post:
    place: str
    name: str
    width: int
    height: int
    kinds: str = "fv"  # f = foto, v = vídeo
    seconds: int = 0  # duração em que a rede costuma cortar ou recusar; 0 = sem aviso

    @property
    def title(self) -> str:
        return f"{self.place}: {self.name}"

    @property
    def ratio(self) -> float:
        return self.width / self.height


_ALL = (
    Post("Instagram", "Reels", 1080, 1920, "v", 180),
    Post("Instagram", "Story", 1080, 1920, "fv", 60),
    Post("Instagram", "Feed em pé (4:5)", 1080, 1350),
    Post("Instagram", "Feed em pé (3:4)", 1080, 1440, "f"),
    Post("Instagram", "Feed quadrado", 1080, 1080),
    Post("Instagram", "Feed deitado", 1080, 566, "f"),
    Post("Instagram", "Capa do Reels", 1080, 1920, "f"),
    Post("Instagram", "Foto de perfil", 720, 720, "f"),
    Post("TikTok", "Vídeo", 1080, 1920, "v"),
    Post("TikTok", "Foto", 1080, 1920, "f"),
    Post("TikTok", "Foto de perfil", 720, 720, "f"),
    Post("YouTube", "Shorts", 1080, 1920, "v", 180),
    Post("YouTube", "Vídeo normal", 1920, 1080, "v"),
    Post("YouTube", "Miniatura", 1280, 720, "f"),
    Post("YouTube", "Capa do canal", 2560, 1440, "f"),
    Post("YouTube", "Foto de perfil", 800, 800, "f"),
    Post("Facebook", "Reels", 1080, 1920, "v"),
    Post("Facebook", "Story", 1080, 1920),
    Post("Facebook", "Feed em pé", 1080, 1350),
    Post("Facebook", "Feed quadrado", 1080, 1080),
    Post("WhatsApp", "Status", 1080, 1920, "fv", 60),
    Post("WhatsApp", "Foto de perfil", 720, 720, "f"),
    Post("Kwai", "Vídeo", 1080, 1920, "v"),
    Post("Pinterest", "Pin", 1000, 1500),
    Post("X", "Post deitado", 1600, 900),
    Post("X", "Post quadrado", 1080, 1080),
)
POSTS = {post.title: post for post in _ALL}


def titles(kind: str) -> list[str]:
    """Nomes para a lista de escolha: ``kind`` é "f" (foto) ou "v" (vídeo)."""
    return [title for title, post in POSTS.items() if kind in post.kinds]
