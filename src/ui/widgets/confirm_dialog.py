"""
Themed Confirmation Dialog
--------------------------

`ConfirmDialog` is a small frameless, palette-aware replacement for the stock
``QMessageBox`` asks (delete / replace confirmations, update offers, notices).
A native message box ignores the app theme entirely - system-styled buttons,
wrong font, square corners - so destructive actions read as bolted-on.

The card itself (badge, title, message, detail box, buttons, painting) lives in
`confirm_card.ConfirmCard`; this class is only what makes it a *window*: modal
top-level flags, `exec()`, accept/reject, centering with screen clamping, and
whole-surface dragging. An in-calendar overlay needs the same card without any
of that, so the two share the mixin rather than a QWidget base - see
`confirm_overlay.ConfirmOverlay`.

Design notes:
- It is a real ``QDialog`` (``exec()`` works) but painted like every other
  frameless window of the app: rounded card, Vazirmatn, palette colors.
- A parentless ``WindowModal`` dialog blocks nothing - modality rides the
  parent chain, and a tray-owned ask has no parent window. Parentless asks
  are ``ApplicationModal``; parented prompts stay ``WindowModal`` so a
  tool-window ask cannot freeze the whole application.
- The card is draggable from any of its blank surfaces (labels and stretches
  pass mouse events through to the dialog; buttons consume their own), with
  the same screen clamping the frameless windows use - a centered dialog is
  only its *initial* position, not a life sentence.
- Besides the two-button ``ask`` there is ``choose`` (three-way questions like
  the update popup's download/ignore/remind) and ``notify`` (single-button
  notices such as "no updates"), so no native message box remains anywhere in
  the app's interactive flows.
"""
from typing import List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QScreen
from PySide6.QtWidgets import QApplication, QDialog

from config import APP_CONFIG
from ui.widgets.confirm_card import EVENT_PREVIEW_MARGIN_PX, ConfirmCard
from utils.ui_helpers import FramelessDragMixin, HoverDriverMixin, arm_keyboard_focus


_DIALOG_WRAPPERS: List[QDialog] = []

# A bare arrow enters the button row from the neutral seat; any of these means
# the user asked for a shortcut, so the key keeps its own owner.
_ARROW_SHORTCUT_MODIFIERS = (Qt.KeyboardModifier.ShiftModifier
                             | Qt.KeyboardModifier.ControlModifier
                             | Qt.KeyboardModifier.AltModifier
                             | Qt.KeyboardModifier.MetaModifier)


def pin_dialog_wrappers(*dialogs: QDialog) -> None:
    """Keep the wrapper of a handed-over dialog until the process ends.

    The static flows (ask/choose/notify) and the controller's directly built
    prompts drop their dialog reference the moment the modal run returns, so
    the C++ side dies mid-run. Under PySide 6.12 that exact deletion is what
    the interpreter's finalization then trips over: an access violation with
    no Python frame at process exit, after all the work already completed
    (0xC0000005 / 0xC0000409, ~40% of exits here). The deletion is safe when
    it happens inside QApplication's own widget sweep at teardown - holding
    the wrapper parks it for exactly that sweep - and the pytest-qt-managed
    shape (qtbot.addWidget, closed + deleteLater'd by the plugin) proves the
    other deletion paths bother nothing.

    Holding is retention of the Python WRAPPER only: the native widgets are
    released at their flow's own end (``exec_centered`` schedules the
    deleteLater once the modal loop has returned; the download card is
    deleted by the controller's dismiss), the pytest-qt-proven mid-run path,
    so a long session accrues inert wrappers - not widget trees.
    """
    _DIALOG_WRAPPERS.extend(dialogs)


class ConfirmDialog(HoverDriverMixin, FramelessDragMixin, ConfirmCard, QDialog):
    """A themed modal ask: icon badge, title, short message, detail box, buttons.

    ``HoverDriverMixin`` gives it the same tray-click hover repair every
    frameless window has: the update popup can appear right after a tray
    interaction left Qt's mouse state stale, and its buttons must react to the
    very first hover without a priming click.
    """

    # The open notice opened under a replacement key, and that key. A newer
    # result of the SAME key re-words this dialog instead of stacking a second
    # window; ordinary (unkeyed) notices are never tracked.
    _active_notice: Optional["ConfirmDialog"] = None
    _active_notice_key: Optional[str] = None

    def __init__(self, parent, title: str, message: str, *, detail: str = "",
                 detail_max_lines: Optional[int] = None, detail_ltr: bool = False,
                 detail_rich: bool = False,
                 confirm_text: str = "تأیید", cancel_text: str = "انصراف",
                 danger: bool = True, width: int = 340,
                 glyph: Optional[str] = None,
                 actions: Optional[List[Tuple[str, str]]] = None):
        """Build the themed ask as a frameless QDialog whose modality and
        stacking follow its parentage: a parentless (tray-owned) ask is
        ApplicationModal and topmost, because WindowModal without a parent
        blocks nothing and an app-wide blocker must stay visible above the
        pinned always-on-top calendar it freezes; a parented prompt keeps
        WindowModal (one tool-window ask must not freeze the whole app) and
        takes no hint, its parent raising it.
        """
        # The mixin's cooperative __init__ builds the card and its fixed width;
        # the window flags below are what make it a dialog, and re-asserting
        # them after is harmless because Qt only evaluates native flags on show.
        super().__init__(parent, title, message, detail=detail,
                         detail_max_lines=detail_max_lines, detail_ltr=detail_ltr,
                         detail_rich=detail_rich,
                         confirm_text=confirm_text, cancel_text=cancel_text,
                         danger=danger, glyph=glyph, width=width, actions=actions)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        # A parentless WindowModal dialog blocks nothing - the modality rides
        # the parent chain, and the tray-owned update family has no parent
        # window at all; two rounds could stack competing prompts. Parentless
        # asks are therefore ApplicationModal, while a parented prompt keeps
        # WindowModal so one tool-window ask cannot freeze the whole app.
        # An app-wide blocker must stay visible while it blocks: without the
        # topmost hint it execs BELOW the always-on-top calendar popup when
        # the two overlap, and the app reads as frozen behind an inert
        # calendar. A parented ask is raised by its parent instead, and this
        # dialog is gone by the time exec() returns, so the hint cannot leak.
        if parent is None:
            self.setWindowFlags(Qt.WindowType.Dialog
                                | Qt.WindowType.FramelessWindowHint
                                | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowModality(
            Qt.WindowModality.ApplicationModal if parent is None
            else Qt.WindowModality.WindowModal)
        # Frameless cards still carry a native title for Alt-Tab / taskbar
        # previews: give every dialog the ACTION's name, not the generic app
        # name, so each surface reads as its own thing.
        self.setWindowTitle(title)
        if APP_CONFIG.ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(APP_CONFIG.ICON_PATH)))
        # Records the neutral seat below, so an arrow can find its way into
        # the button row from it.
        self._neutral_seat = False
        if danger and actions is None:
            # The user opened this card on purpose (the Delete key, a row's
            # trash action), so Enter is their yes. Cancel keeps Esc and the
            # «انصراف» click as the way out.
            self.confirm_button.setDefault(True)
            self.cancel_button.setDefault(False)
            self.confirm_button.setFocus(Qt.FocusReason.OtherFocusReason)
        elif not danger:
            # Update offers and other ordinary asks appear on their own -
            # often while the user is typing in another program. Give the
            # dialog itself the initial seat and take the buttons out of
            # Qt's auto-default chain, so a stray Space/Return/Enter cannot
            # accept the ask; Tab still walks to the buttons, and Enter or
            # Space on a focused button still activates it (FocusRingButton).
            for button in self.buttons:
                button.setAutoDefault(False)
                button.setDefault(False)
            self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
            self.setFocus(Qt.FocusReason.OtherFocusReason)
            self._neutral_seat = True

    def keyPressEvent(self, event):
        # The neutral seat has no place in the button row, so a bare arrow
        # enters the row from the side it points at: Left lands on the row's
        # leftmost action, Right on its rightmost. From there the card's own
        # row walk takes over.
        if (self._neutral_seat
                and QApplication.focusWidget() is self
                and not event.modifiers() & _ARROW_SHORTCUT_MODIFIERS
                and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right)):
            line = [button for button in reversed(self.buttons)
                    if button.isVisible() and button.isEnabled()]
            if line:
                arm_keyboard_focus(line[0] if event.key() == Qt.Key.Key_Left
                                   else line[-1])
                event.accept()
                return
        super().keyPressEvent(event)

    def _finish_choice(self, kind: str) -> None:
        """Close the dialog, remembering which action was clicked.

        Ghost buttons keep reject semantics (Esc, result codes, callers that
        only look at the dialog result); every other kind accepts.
        """
        if kind == "ghost":
            self.reject()
        else:
            self.accept()

    # --- dragging ---------------------------------------------------------------
    # FramelessDragMixin supplies the mouse-event routing: blank-card presses
    # start a drag, buttons consume their own events.

    def center_over_parent(self, parent, screen=None):
        """Center over ``parent`` - or, without a visible parent, over
        ``screen`` (the tray's screen for the tray-owned family), falling back
        to the primary work area when neither - clamped so a dialog near an
        edge stays fully on it. A parented dialog ignores ``screen``: the work
        area it shares with its parent is the meaningful one."""
        if parent is not None and parent.isVisible():
            # mapToGlobal, not geometry(): geometry() is parent-relative for a
            # child widget, so a dialog centered over one would land at that
            # relative offset on the screen instead.
            center = parent.mapToGlobal(parent.rect().center())
            self.move(center.x() - self.width() // 2,
                      center.y() - self.height() // 2)
        else:
            # Tray-only flows (update popup, download results) have no visible
            # parent; centering over the tray's screen beats Qt's default
            # corner-ish placement for a parentless dialog.
            if screen is None:
                screen = QApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                # The half-open right()+1-size bound is the one rule
                # clamp_popup_to_work_area computes (there it is load-bearing:
                # the outer clamp is left+margin). Here the outer left/top max
                # is the exact-fit clamp - any width the inner bound would
                # drop under left is re-floored by it either way.
                self.move(max(geo.left(),
                              min(geo.center().x() - self.width() // 2,
                                  geo.right() + 1 - self.width())),
                          max(geo.top(),
                              min(geo.center().y() - self.height() // 2,
                                  geo.bottom() + 1 - self.height())))
            return
        # Centering over a parent parked near a screen edge (the 305px calendar
        # sits bottom-right) can push a 340px dialog partly off-screen; the drag
        # clamp only helps while dragging, so clamp the centered position against
        # the parent's screen here.
        screen = parent.screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left(), min(self.x(), geo.right() - self.width()))
            y = max(geo.top(), min(self.y(), geo.bottom() - self.height()))
            self.move(x, y)

    # --- ready-made flows -------------------------------------------------------

    def exec_centered(self, parent=None, screen=None):
        """The shared tail of every dialog flow: size, center, run modally,
        then release the native widgets.

        Callers that must keep a reference to the dialog itself (the update
        popup raises it when a manual check lands while it is up) build it by
        hand and end with this method instead of duplicating the tail; the
        ready-made flows below go through it too, so a change to how dialogs
        are presented cannot diverge between them. ``screen`` names the work
        area for a parentless run (the tray's screen, for the tray-owned
        family). Returns the QDialog exec() result code.

        The deleteLater after exec is the retention contract's other half:
        the modal run is over, so the native widgets are gone at the next
        event-loop turn and only the pinned wrapper (see
        ``pin_dialog_wrappers``) survives as an inert shell the teardown
        sweep disposes safely - bounded memory without giving up the
        exit-crash protection.
        """
        self._refit()
        self.center_over_parent(parent, screen)
        result = self.exec()
        self.deleteLater()
        return result

    @staticmethod
    def ask(parent, title: str, message: str, *, detail: str = "",
             confirm_text: str = "تأیید", cancel_text: str = "انصراف", danger: bool = True,
             glyph: Optional[str] = None, width: int = 340,
             screen: Optional[QScreen] = None, event_preview: bool = False) -> bool:
        """Build, center over ``parent`` (or ``screen`` when parentless) and run
        the dialog; True on confirm."""
        dialog = ConfirmDialog(parent, title, message,
                               detail="" if event_preview else detail,
                               confirm_text=confirm_text, cancel_text=cancel_text,
                               danger=danger, glyph=glyph, width=width)
        if event_preview and parent is not None:
            dialog.set_event_preview(detail, parent.height() - 2 * EVENT_PREVIEW_MARGIN_PX)
        pin_dialog_wrappers(dialog)
        return dialog.exec_centered(parent, screen) == QDialog.DialogCode.Accepted

    @staticmethod
    def choose(parent, title: str, message: str, *,
               actions: List[Tuple[str, str]], danger: bool = False,
               detail: str = "", glyph: Optional[str] = None,
               width: int = 340,
               screen: Optional[QScreen] = None) -> Optional[str]:
        """Run an N-way ask and return the clicked action's text (None = dismissed).

        The caption IS the answer's address: callers branch on the exact text
        they passed in (the update round keys its three-way choice off
        ``"دانلود"``/``"نادیده گرفتن"``), so re-wording an action is a behavior
        change, not a cosmetic one.
        """
        dialog = ConfirmDialog(parent, title, message, danger=danger, detail=detail,
                               glyph=glyph, actions=actions, width=width)
        pin_dialog_wrappers(dialog)
        dialog.exec_centered(parent, screen)
        return dialog.choice

    @staticmethod
    def notify(parent, title: str, message: str, *, detail: str = "",
               danger: bool = False,
               glyph: Optional[str] = None, button_text: str = "باشه",
               width: int = 340, key: Optional[str] = None,
               screen: Optional[QScreen] = None) -> None:
        """Single-button themed notice (replaces the stock informational boxes).

        Takes the same ``detail`` line as ``ask``/``choose`` so a notice can show
        a breakdown under its headline.

        Failure notices (``danger=True``) style the OK button in the holiday red
        of the destructive actions instead of the accent blue, so an error dialog
        reads as an error at a glance - icon, badge and button all agree.

        ``key`` opts a notice into single-instance replacement: while a notice
        opened under the same key is up, a new call re-words it in place and
        raises it rather than opening a second window. Unkeyed notices (every
        other caller) keep the ordinary, untracked modal behavior.
        """
        if key is None:
            ConfirmDialog.choose(parent, title, message,
                                 actions=[(button_text, "danger" if danger else "accent")],
                                 danger=danger, detail=detail, glyph=glyph, width=width,
                                 screen=screen)
            return
        existing = ConfirmDialog._active_notice
        if existing is not None and ConfirmDialog._active_notice_key == key:
            existing.apply_notice(title, message, detail=detail, danger=danger,
                                  glyph=glyph, button_text=button_text)
            existing.setWindowTitle(title)
            existing.raise_()
            existing.activateWindow()
            return
        dialog = ConfirmDialog(parent, title, message, detail=detail, danger=danger,
                               glyph=glyph, width=width,
                               actions=[(button_text, "danger" if danger else "accent")])
        pin_dialog_wrappers(dialog)
        ConfirmDialog._active_notice = dialog
        ConfirmDialog._active_notice_key = key
        try:
            dialog.exec_centered(parent, screen)
        finally:
            ConfirmDialog._clear_active_notice(dialog)

    @staticmethod
    def _clear_active_notice(dialog) -> None:
        """Drop the tracked notice only if it is still ``dialog``.

        The identity guard is what stops an older, dismissed dialog's cleanup
        from clearing a newer instance that already took the slot.
        """
        if ConfirmDialog._active_notice is dialog:
            ConfirmDialog._active_notice = None
            ConfirmDialog._active_notice_key = None

    @staticmethod
    def dismiss_active_notice(key: str) -> bool:
        """Reject the open notice opened under ``key``; True if one was dismissed.

        The tracked references are cleared BEFORE rejecting: the dialog's own
        ``finally`` then sees a non-matching identity and cannot double-clear (or
        clear a newer instance). A second call finds the reference clear and is a
        no-op, so it is safe to call again.
        """
        dialog = ConfirmDialog._active_notice
        if dialog is None or ConfirmDialog._active_notice_key != key:
            return False
        ConfirmDialog._active_notice = None
        ConfirmDialog._active_notice_key = None
        dialog.reject()
        return True
