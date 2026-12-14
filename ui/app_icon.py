"""Shared application identity for the game and analysis windows."""

import ctypes
from functools import lru_cache
from pathlib import Path
import sys

import pygame


def set_app_id():
    """Group the windows under ACBP in the Windows taskbar."""
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ACBP.BoardGame")


@lru_cache(maxsize=12)
def icon(size: int, *, backdrop: bool = True) -> pygame.Surface:
    # Render independently of the display format so this also works before set_mode.
    portrait = pygame.image.load(str(Path(__file__).with_name("art") / "gpt.png"))
    if backdrop:
        tile = pygame.Surface(portrait.get_size(), pygame.SRCALPHA)
        pygame.draw.rect(tile, "#FBF8F1", tile.get_rect(), border_radius=tile.get_width() // 5)
        tile.blit(portrait, (0, 0))
        portrait = tile
    return pygame.transform.smoothscale(portrait, (size, size))
