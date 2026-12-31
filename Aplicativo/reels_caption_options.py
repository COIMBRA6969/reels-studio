"""Store explicit caption choices and apply them to an ASS style."""

from dataclasses import asdict, dataclass


FONT_CHOICES = {"": "Automática", "Arial": "Arial", "Arial Black": "Arial Black",
                "Georgia": "Georgia", "Constantia": "Constantia"}
COLOR_CHOICES = {"": "Automática", "white": "Branca", "yellow": "Amarela"}
SIZE_CHOICES = {"auto": "Automático", "small": "Pequeno", "medium": "Médio", "large": "Grande"}
POSITION_CHOICES = {"auto": "Automática", "top": "Em cima", "middle": "No meio", "bottom": "Embaixo"}

_CHOICES = {"font": FONT_CHOICES, "color": COLOR_CHOICES, "size": SIZE_CHOICES,
            "position": POSITION_CHOICES}
_COLORS = {"white": (255, 255, 255), "yellow": (255, 228, 89)}
_SIZES = {"small": 60, "medium": 75, "large": 92}
_POSITIONS = {"top": (540, 450), "middle": (540, 960), "bottom": (540, 1410)}


@dataclass(frozen=True)
class CaptionOptions:
    font: str = ""
    color: str = ""
    size: str = "auto"
    position: str = "auto"

    def __post_init__(self) -> None:
        for field, choices in _CHOICES.items():
            value = getattr(self, field)
            if not isinstance(value, str) or value not in choices:
                raise ValueError("Escolha uma das opções de legenda do Reels Studio.")

    @classmethod
    def from_record(cls, record: object) -> "CaptionOptions":
        if not isinstance(record, dict):
            return cls()
        options = {}
        for field, choices in _CHOICES.items():
            value = record.get(field)
            if isinstance(value, str) and value in choices:
                options[field] = value
        return cls(**options)

    def to_record(self) -> dict[str, str]:
        return asdict(self)

    @property
    def has_overrides(self) -> bool:
        return bool(self.font or self.color or self.size != "auto" or self.position != "auto")

    @property
    def anchor(self) -> tuple[int, int] | None:
        return _POSITIONS.get(self.position)


def apply_caption_options(style: dict | None, options: CaptionOptions) -> dict:
    """Overlay user choices on a copy of the reference or default style."""
    if style is None:
        from reels_caption_style import _fallback

        result = _fallback("Estilo do Reels Studio selecionado.")
    else:
        result = style.copy()
    if options.font:
        result.update(font=options.font, bold=options.font != "Arial Black", italic=False, scale_x=100)
    if options.color:
        result["primary_rgb"] = _COLORS[options.color]
    if options.size != "auto":
        result["size1080"] = _SIZES[options.size]
    if options.anchor is not None:
        result["center1080"] = options.anchor
    return result
