"""
themed_combo.py ver 1.0
For CogniFinance ver 0.9.73

ThemedComboBox, moved out of settings_tab.py so quick_add.py (shared by
Simple Home and Simple Money) can use it without importing the whole
Settings tab. The class is unchanged from settings_tab.py v1.5.

Why it exists: the native combo popup draws black bars above and below
the list in light theme. This restyles the popup container after it is
shown. Use it for EVERY combo on a themed screen, and forward the theme
with set_dark_theme(); a plain QComboBox gets neither the fix nor the
theme.
"""
from PyQt6.QtWidgets import QComboBox, QFrame
from PyQt6.QtCore import Qt, QTimer


class ThemedComboBox(QComboBox):
    """QComboBox that fixes native popup frame artifacts using stylesheet.
    
    Uses the default view and applies a theme-aware stylesheet to the
    popup container (QComboBoxPrivateContainer) after showPopup().
    This works with the global QSS selectors from ui_main.py.
    """
    
    LIGHT_BG = "#F9FAFB"
    LIGHT_BORDER = "#E5E7EB"
    LIGHT_TEXT = "#111827"
    LIGHT_SEL_BG = "#F3F4F6"
    LIGHT_SEL_TEXT = "#10B981"
    
    DARK_BG = "#1A1D24"
    DARK_BORDER = "#2D323C"
    DARK_TEXT = "#F3F4F6"
    DARK_SEL_BG = "#2A2F3A"
    DARK_SEL_TEXT = "#10B981"
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._is_dark_theme = False
    
    def _colors(self):
        if self._is_dark_theme:
            return (self.DARK_BG, self.DARK_BORDER, self.DARK_TEXT,
                    self.DARK_SEL_BG, self.DARK_SEL_TEXT)
        return (self.LIGHT_BG, self.LIGHT_BORDER, self.LIGHT_TEXT,
                self.LIGHT_SEL_BG, self.LIGHT_SEL_TEXT)
    
    def _apply_popup_style(self):
        """Apply stylesheet to the popup container window."""
        view = self.view()
        if view is None:
            return
        
        popup = view.window()
        if popup is None or popup is self:
            return
        
        bg, border, text, sel_bg, sel_text = self._colors()
        
        # Style the popup container window
        popup.setStyleSheet(f"""
            QWidget {{
                background-color: {bg};
                color: {text};
                border: 1px solid {border};
                border-radius: 6px;
            }}
            QListView {{
                background-color: {bg};
                color: {text};
                border: none;
                outline: none;
            }}
            QListView::item:selected {{
                background-color: {sel_bg};
                color: {sel_text};
            }}
        """)
        popup.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        
        # Also style the view
        view.setStyleSheet(f"""
            QListView {{
                background-color: {bg};
                color: {text};
                border: none;
                outline: none;
            }}
            QListView::item:selected {{
                background-color: {sel_bg};
                color: {sel_text};
            }}
        """)
        view.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        
        # Remove view frame
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setFrameShadow(QFrame.Shadow.Plain)
        view.setLineWidth(0)
        view.setMidLineWidth(0)
    
    def showPopup(self):
        super().showPopup()
        # Popup created lazily; fix after event loop processes
        QTimer.singleShot(0, self._apply_popup_style)
    
    def set_dark_theme(self, is_dark: bool):
        """Update theme and re-apply style on next showPopup."""
        self._is_dark_theme = is_dark
