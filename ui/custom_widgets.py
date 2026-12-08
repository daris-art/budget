# ui/custom_widgets.py

from PyQt6.QtWidgets import QComboBox
from PyQt6.QtGui import QColor, QPalette, QWheelEvent
from PyQt6.QtCore import Qt, QTimer

class NoScrollComboBox(QComboBox):
    """
    Une QComboBox personnalisée qui ignore les événements de la molette
    tout en restant utilisable au clavier et au Tab.
    """
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._dark_popup = False

    def set_dark_popup(self, enabled: bool) -> None:
        """Configure l'apparence de la liste réellement affichée à l'ouverture."""
        self._dark_popup = enabled
        self._style_popup()

    def _style_popup(self) -> None:
        popup = self.view()
        if self._dark_popup:
            background = '#2B2B2B'
            foreground = '#F0F0F0'
            selected_background = '#3D6EA8'
            selected_foreground = '#FFFFFF'
        else:
            background = '#FFFFFF'
            foreground = '#202020'
            selected_background = '#3D6EA8'
            selected_foreground = '#FFFFFF'

        style = f"""
            QListView, QAbstractItemView {{
                background-color: {background};
                color: {foreground};
                selection-background-color: {selected_background};
                selection-color: {selected_foreground};
                border: 1px solid #555555;
            }}
            QListView::item, QAbstractItemView::item {{
                background-color: {background};
                color: {foreground};
                padding: 4px 8px;
            }}
            QListView::item:selected, QAbstractItemView::item:selected {{
                background-color: {selected_background};
                color: {selected_foreground};
            }}
        """
        popup.setStyleSheet(style)
        viewport = popup.viewport()
        viewport.setStyleSheet(
            f"background-color: {background}; color: {foreground};"
        )
        palette = viewport.palette()
        palette.setColor(QPalette.ColorRole.Base, QColor(background))
        palette.setColor(QPalette.ColorRole.Text, QColor(foreground))
        viewport.setPalette(palette)
        viewport.setAutoFillBackground(True)

    def showPopup(self) -> None:
        # Le style est réappliqué après la création/affichage du popup natif.
        self._style_popup()
        super().showPopup()
        self._style_popup()
        QTimer.singleShot(0, self._style_popup)

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()
