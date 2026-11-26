from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def make_copy_link_button(link: str) -> InlineKeyboardButton | None:
    """Return a native CopyTextButton InlineKeyboardButton if supported, else None."""
    if not link or len(link) > 256:
        return None
    try:
        from aiogram.types import CopyTextButton

        return InlineKeyboardButton(
            text="📋 Link Copy ကူးရန်",
            copy_text=CopyTextButton(text=link),
        )
    except (ImportError, AttributeError):
        return None


def with_copy_button(
    link: str, kb: InlineKeyboardMarkup | None = None
) -> InlineKeyboardMarkup | None:
    """Prepend a '📋 Link Copy ကူးရန်' button as the first row of an InlineKeyboardMarkup.

    Preserves all existing buttons below the copy button. Returns None if there are
    no buttons at all (preventing Telegram BUTTONS_EMPTY errors).
    """
    btn = make_copy_link_button(link)
    rows: list[list[InlineKeyboardButton]] = []
    if btn:
        rows.append([btn])
    if kb and kb.inline_keyboard:
        rows.extend(kb.inline_keyboard)

    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)
