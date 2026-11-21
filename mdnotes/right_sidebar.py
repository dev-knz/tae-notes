"""Barra lateral direita: Timer Pomodoro e Lista de Tarefas persistente."""

from __future__ import annotations

import json
import uuid

from PySide6.QtCore import QEvent, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressBar,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import icons
from .theme import Palette

TASK_ID_ROLE = Qt.ItemDataRole.UserRole

MODE_FOCUS = "focus"
MODE_SHORT_BREAK = "short_break"
MODE_LONG_BREAK = "long_break"

DEFAULT_DURATIONS: dict[str, int] = {
    MODE_FOCUS: 25,
    MODE_SHORT_BREAK: 5,
    MODE_LONG_BREAK: 15,
}

MODE_LABELS: dict[str, str] = {
    MODE_FOCUS: "Foco",
    MODE_SHORT_BREAK: "Pausa curta",
    MODE_LONG_BREAK: "Pausa longa",
}


class _TaskRowWidget(QWidget):
    """Linha individual da lista de tarefas com checkbox, texto editável e botão excluir."""

    toggled = Signal(str)
    renamed = Signal(str, str)
    deleted = Signal(str)

    def __init__(
        self,
        task_id: str,
        text: str,
        done: bool,
        palette: Palette | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.task_id = task_id
        self._text = text
        self._done = done
        self._palette = palette

        self.check_btn = QToolButton(self)
        self.check_btn.setIconSize(QSize(15, 15))
        self.check_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_btn.setToolTip("Concluir / reabrir tarefa  (Espaço)")
        self.check_btn.clicked.connect(lambda: self.toggled.emit(self.task_id))

        self.label = QLabel(text, self)
        self.label.setObjectName("TaskItemLabelDone" if done else "TaskItemLabel")
        self.label.setToolTip(text)
        self.label.setWordWrap(False)
        self.label.installEventFilter(self)

        self.editor = QLineEdit(text, self)
        self.editor.setObjectName("TaskInlineEdit")
        self.editor.hide()
        self.editor.editingFinished.connect(self._commit_edit)
        self.editor.installEventFilter(self)

        self.delete_btn = QToolButton(self)
        self.delete_btn.setIconSize(QSize(13, 13))
        self.delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_btn.setToolTip("Excluir tarefa  (Del)")
        self.delete_btn.clicked.connect(lambda: self.deleted.emit(self.task_id))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(6)
        layout.addWidget(self.check_btn)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.editor, 1)
        layout.addWidget(self.delete_btn)

        self.apply_theme(palette)

    def apply_theme(self, palette: Palette | None) -> None:
        self._palette = palette
        muted = palette.muted if palette else "#8f8e8a"
        text_color = palette.text_strong if palette else "#37352f"
        check_icon = "check_square" if self._done else "square"
        check_color = muted if self._done else text_color
        self.check_btn.setIcon(icons.icon(check_icon, check_color))
        self.delete_btn.setIcon(icons.icon("close", muted))
        self.label.setObjectName("TaskItemLabelDone" if self._done else "TaskItemLabel")
        if palette:
            strike = "line-through" if self._done else "none"
            fg = palette.muted if self._done else palette.text
            self.label.setStyleSheet(
                f"color: {fg}; text-decoration: {strike}; background: transparent;"
            )

    def start_edit(self) -> None:
        self.editor.setText(self._text)
        self.label.hide()
        self.editor.show()
        self.editor.setFocus()
        self.editor.selectAll()

    def _cancel_edit(self) -> None:
        self.editor.hide()
        self.label.show()

    def _commit_edit(self) -> None:
        if not self.editor.isVisible():
            return
        new_text = self.editor.text().strip()
        self.editor.hide()
        self.label.show()
        if new_text and new_text != self._text:
            self._text = new_text
            self.label.setText(new_text)
            self.label.setToolTip(new_text)
            self.renamed.emit(self.task_id, new_text)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.label and event.type() == QEvent.Type.MouseButtonDblClick:
            self.start_edit()
            return True
        if obj is self.editor and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._cancel_edit()
                return True
        return super().eventFilter(obj, event)


class RightSidebar(QFrame):
    """Painel lateral direito com Timer Pomodoro e Lista de Tarefas."""

    pomodoroPhaseFinished = Signal(str, int)  # (modo_encerrado, ciclos_concluidos)
    pomodoroTick = Signal(str, int, bool)     # (modo_atual, segundos_restantes, rodando)
    tasksChanged = Signal()

    def __init__(self, settings: QSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("RightSidebar")
        self.setMinimumWidth(235)
        self._settings = settings if settings is not None else QSettings()
        self._palette: Palette | None = None

        # Estado do Pomodoro
        self._mode: str = MODE_FOCUS
        self._durations: dict[str, int] = self._load_durations()
        self._completed_cycles: int = max(0, int(self._settings.value("pomodoroCycles", 0)))
        self._total_seconds: int = self._durations[self._mode] * 60
        self._remaining_seconds: int = self._total_seconds
        self._running: bool = False

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_tick)

        # Estado das Tarefas
        self._tasks: list[dict] = self._load_tasks()

        self._build_ui()
        self._update_pomodoro_ui()
        self._rebuild_tasks_ui()

    # ------------------------------------------------------------------ #
    # Construção da interface                                            #
    # ------------------------------------------------------------------ #

    def _build_ui(self) -> None:
        # ---- Seção 1: Pomodoro ----
        self.pomo_title = QLabel("Pomodoro")
        self.pomo_title.setObjectName("PanelTitle")

        self.cycle_badge = QLabel("0 ciclos")
        self.cycle_badge.setObjectName("PanelBadge")
        self.cycle_badge.setToolTip("Ciclos de foco concluídos")

        self.reset_cycles_btn = QToolButton()
        self.reset_cycles_btn.setIconSize(QSize(13, 13))
        self.reset_cycles_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_cycles_btn.setToolTip("Zerar contador de ciclos")
        self.reset_cycles_btn.clicked.connect(self.reset_pomodoro_cycles)

        pomo_header = QHBoxLayout()
        pomo_header.setContentsMargins(14, 12, 10, 6)
        pomo_header.setSpacing(4)
        pomo_header.addWidget(self.pomo_title, 1)
        pomo_header.addWidget(self.cycle_badge)
        pomo_header.addWidget(self.reset_cycles_btn)

        # Seletor de modo (Foco | Pausa | Longa)
        self.focus_mode_btn = QPushButton("Foco")
        self.short_break_btn = QPushButton("Pausa")
        self.long_break_btn = QPushButton("Longa")
        self._mode_buttons: dict[str, QPushButton] = {
            MODE_FOCUS: self.focus_mode_btn,
            MODE_SHORT_BREAK: self.short_break_btn,
            MODE_LONG_BREAK: self.long_break_btn,
        }
        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(10, 0, 10, 6)
        mode_row.setSpacing(4)
        for mode_key, btn in self._mode_buttons.items():
            btn.setObjectName("PomodoroModeBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, m=mode_key: self.set_pomodoro_mode(m))
            mode_row.addWidget(btn, 1)

        # Cartão do relógio Pomodoro
        self.pomo_card = QFrame()
        self.pomo_card.setObjectName("PomodoroCard")

        self.minus_min_btn = QToolButton()
        self.minus_min_btn.setIconSize(QSize(14, 14))
        self.minus_min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.minus_min_btn.setToolTip("Diminuir 1 minuto")
        self.minus_min_btn.clicked.connect(lambda: self.adjust_pomodoro_minutes(-1))

        self.time_label = QLabel("25:00")
        self.time_label.setObjectName("PomodoroTime")
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.plus_min_btn = QToolButton()
        self.plus_min_btn.setIconSize(QSize(14, 14))
        self.plus_min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.plus_min_btn.setToolTip("Aumentar 1 minuto")
        self.plus_min_btn.clicked.connect(lambda: self.adjust_pomodoro_minutes(+1))

        time_row = QHBoxLayout()
        time_row.setContentsMargins(4, 2, 4, 0)
        time_row.addWidget(self.minus_min_btn)
        time_row.addWidget(self.time_label, 1)
        time_row.addWidget(self.plus_min_btn)

        self.status_label = QLabel("Pronto para focar")
        self.status_label.setObjectName("PomodoroStatus")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("PomodoroProgress")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)

        self.start_pause_btn = QPushButton("Iniciar")
        self.start_pause_btn.setObjectName("PomodoroPrimaryBtn")
        self.start_pause_btn.setIconSize(QSize(14, 14))
        self.start_pause_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_pause_btn.clicked.connect(self.toggle_pomodoro)

        self.reset_btn = QToolButton()
        self.reset_btn.setIconSize(QSize(15, 15))
        self.reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_btn.setToolTip("Reiniciar timer")
        self.reset_btn.clicked.connect(self.reset_pomodoro)

        self.skip_btn = QToolButton()
        self.skip_btn.setIconSize(QSize(15, 15))
        self.skip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.skip_btn.setToolTip("Pular para a próxima etapa")
        self.skip_btn.clicked.connect(self.skip_pomodoro_phase)

        controls_row = QHBoxLayout()
        controls_row.setContentsMargins(0, 2, 0, 0)
        controls_row.setSpacing(6)
        controls_row.addWidget(self.start_pause_btn, 1)
        controls_row.addWidget(self.reset_btn)
        controls_row.addWidget(self.skip_btn)

        card_layout = QVBoxLayout(self.pomo_card)
        card_layout.setContentsMargins(10, 10, 10, 10)
        card_layout.setSpacing(6)
        card_layout.addLayout(time_row)
        card_layout.addWidget(self.status_label)
        card_layout.addWidget(self.progress_bar)
        card_layout.addLayout(controls_row)

        card_wrap = QHBoxLayout()
        card_wrap.setContentsMargins(10, 0, 10, 10)
        card_wrap.addWidget(self.pomo_card)

        # ---- Divisor ----
        divider = QFrame()
        divider.setObjectName("SidebarDivider")

        # ---- Seção 2: Lista de Tarefas ----
        self.tasks_title = QLabel("Tarefas")
        self.tasks_title.setObjectName("PanelTitle")

        self.tasks_badge = QLabel("0/0")
        self.tasks_badge.setObjectName("PanelBadge")
        self.tasks_badge.setToolTip("Tarefas concluídas / total")

        self.clear_done_btn = QToolButton()
        self.clear_done_btn.setIconSize(QSize(14, 14))
        self.clear_done_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_done_btn.setToolTip("Limpar tarefas concluídas")
        self.clear_done_btn.clicked.connect(self.clear_completed_tasks)

        tasks_header = QHBoxLayout()
        tasks_header.setContentsMargins(14, 10, 10, 6)
        tasks_header.setSpacing(4)
        tasks_header.addWidget(self.tasks_title, 1)
        tasks_header.addWidget(self.tasks_badge)
        tasks_header.addWidget(self.clear_done_btn)

        self.task_input = QLineEdit()
        self.task_input.setObjectName("TaskInput")
        self.task_input.setPlaceholderText("Nova tarefa…  (Enter)")
        self.task_input.returnPressed.connect(self._on_add_task_submitted)

        self.add_task_btn = QToolButton()
        self.add_task_btn.setIconSize(QSize(15, 15))
        self.add_task_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_task_btn.setToolTip("Adicionar tarefa")
        self.add_task_btn.clicked.connect(self._on_add_task_submitted)

        input_row = QHBoxLayout()
        input_row.setContentsMargins(10, 0, 10, 6)
        input_row.setSpacing(4)
        input_row.addWidget(self.task_input, 1)
        input_row.addWidget(self.add_task_btn)

        self.task_list = QListWidget()
        self.task_list.setObjectName("TaskList")
        self.task_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.task_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.task_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.task_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.task_list.customContextMenuRequested.connect(self._show_task_context_menu)
        self.task_list.installEventFilter(self)

        self.empty_tasks_label = QLabel("Nenhuma tarefa adicionada")
        self.empty_tasks_label.setObjectName("EmptyListLabel")
        self.empty_tasks_label.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(pomo_header)
        layout.addLayout(mode_row)
        layout.addLayout(card_wrap)
        layout.addWidget(divider)
        layout.addLayout(tasks_header)
        layout.addLayout(input_row)
        layout.addWidget(self.empty_tasks_label)
        layout.addWidget(self.task_list, 1)

    # ------------------------------------------------------------------ #
    # Lógica do Timer Pomodoro                                           #
    # ------------------------------------------------------------------ #

    def _load_durations(self) -> dict[str, int]:
        durations = dict(DEFAULT_DURATIONS)
        raw = self._settings.value("pomodoroDurations", "", str)
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    for k in DEFAULT_DURATIONS:
                        if k in parsed:
                            durations[k] = max(1, min(120, int(parsed[k])))
            except (ValueError, TypeError):
                pass
        return durations

    def _save_durations(self) -> None:
        self._settings.setValue("pomodoroDurations", json.dumps(self._durations))

    def _save_cycles(self) -> None:
        self._settings.setValue("pomodoroCycles", self._completed_cycles)

    @property
    def pomodoro_mode(self) -> str:
        return self._mode

    @property
    def remaining_seconds(self) -> int:
        return self._remaining_seconds

    @property
    def is_pomodoro_running(self) -> bool:
        return self._running

    @property
    def completed_cycles(self) -> int:
        return self._completed_cycles

    def format_remaining_time(self) -> str:
        mins, secs = divmod(max(0, self._remaining_seconds), 60)
        return f"{mins:02d}:{secs:02d}"

    def set_pomodoro_mode(self, mode: str) -> None:
        if mode not in DEFAULT_DURATIONS:
            return
        self._timer.stop()
        self._running = False
        self._mode = mode
        self._total_seconds = self._durations[mode] * 60
        self._remaining_seconds = self._total_seconds
        self._update_pomodoro_ui()
        self.pomodoroTick.emit(self._mode, self._remaining_seconds, self._running)

    def toggle_pomodoro(self) -> None:
        if self._running:
            self.pause_pomodoro()
        else:
            self.start_pomodoro()

    def start_pomodoro(self) -> None:
        if self._remaining_seconds <= 0:
            self._total_seconds = self._durations[self._mode] * 60
            self._remaining_seconds = self._total_seconds
        self._running = True
        self._timer.start()
        self._update_pomodoro_ui()
        self.pomodoroTick.emit(self._mode, self._remaining_seconds, self._running)

    def pause_pomodoro(self) -> None:
        self._running = False
        self._timer.stop()
        self._update_pomodoro_ui()
        self.pomodoroTick.emit(self._mode, self._remaining_seconds, self._running)

    def reset_pomodoro(self) -> None:
        self._running = False
        self._timer.stop()
        self._total_seconds = self._durations[self._mode] * 60
        self._remaining_seconds = self._total_seconds
        self._update_pomodoro_ui()
        self.pomodoroTick.emit(self._mode, self._remaining_seconds, self._running)

    def adjust_pomodoro_minutes(self, delta_minutes: int) -> None:
        current_mins = self._durations[self._mode]
        new_mins = max(1, min(120, current_mins + delta_minutes))
        if new_mins == current_mins and self._remaining_seconds == self._total_seconds:
            return
        self._durations[self._mode] = new_mins
        self._save_durations()
        if not self._running:
            self._total_seconds = new_mins * 60
            self._remaining_seconds = self._total_seconds
        else:
            self._total_seconds = max(60, self._total_seconds + delta_minutes * 60)
            self._remaining_seconds = max(1, self._remaining_seconds + delta_minutes * 60)
        self._update_pomodoro_ui()
        self.pomodoroTick.emit(self._mode, self._remaining_seconds, self._running)

    def skip_pomodoro_phase(self) -> None:
        next_mode = self._next_mode_for(self._mode, self._completed_cycles)
        self.set_pomodoro_mode(next_mode)

    def reset_pomodoro_cycles(self) -> None:
        self._completed_cycles = 0
        self._save_cycles()
        self._update_pomodoro_ui()

    @staticmethod
    def _next_mode_for(current_mode: str, completed_cycles: int) -> str:
        if current_mode == MODE_FOCUS:
            return MODE_LONG_BREAK if (completed_cycles > 0 and completed_cycles % 4 == 0) else MODE_SHORT_BREAK
        return MODE_FOCUS

    def _on_tick(self) -> None:
        if self._remaining_seconds > 1:
            self._remaining_seconds -= 1
            self._update_pomodoro_ui()
            self.pomodoroTick.emit(self._mode, self._remaining_seconds, self._running)
            return

        # Etapa concluída
        self._remaining_seconds = 0
        self._running = False
        self._timer.stop()
        finished_mode = self._mode
        if finished_mode == MODE_FOCUS:
            self._completed_cycles += 1
            self._save_cycles()

        QApplication.beep()
        next_mode = self._next_mode_for(finished_mode, self._completed_cycles)
        self._mode = next_mode
        self._total_seconds = self._durations[next_mode] * 60
        self._remaining_seconds = self._total_seconds
        self._update_pomodoro_ui(just_finished=finished_mode)
        self.pomodoroPhaseFinished.emit(finished_mode, self._completed_cycles)
        self.pomodoroTick.emit(self._mode, self._remaining_seconds, self._running)

    def _update_pomodoro_ui(self, just_finished: str | None = None) -> None:
        for mode_key, btn in self._mode_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(mode_key == self._mode)
            btn.blockSignals(False)

        self.time_label.setText(self.format_remaining_time())
        unit = "ciclo" if self._completed_cycles == 1 else "ciclos"
        self.cycle_badge.setText(f"{self._completed_cycles} {unit}")

        total = max(1, self._total_seconds)
        elapsed = max(0, min(total, total - self._remaining_seconds))
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(elapsed)

        color = self._palette.text_strong if self._palette else "#37352f"
        if self._running:
            self.start_pause_btn.setText("Pausar")
            self.start_pause_btn.setIcon(icons.icon("pause", color))
            if self._mode == MODE_FOCUS:
                self.status_label.setText("Em foco…")
            elif self._mode == MODE_SHORT_BREAK:
                self.status_label.setText("Em pausa curta…")
            else:
                self.status_label.setText("Em pausa longa…")
        else:
            is_paused_midway = 0 < self._remaining_seconds < self._total_seconds
            self.start_pause_btn.setText("Retomar" if is_paused_midway else "Iniciar")
            self.start_pause_btn.setIcon(icons.icon("play", color))
            if just_finished == MODE_FOCUS:
                self.status_label.setText("Foco concluído! Hora de pausar.")
            elif just_finished in (MODE_SHORT_BREAK, MODE_LONG_BREAK):
                self.status_label.setText("Pausa concluída! Pronto para focar.")
            elif is_paused_midway:
                self.status_label.setText(f"{MODE_LABELS[self._mode]} (pausado)")
            elif self._mode == MODE_FOCUS:
                self.status_label.setText("Pronto para focar")
            else:
                self.status_label.setText(f"Pronto para {MODE_LABELS[self._mode].lower()}")

    # ------------------------------------------------------------------ #
    # Lógica da Lista de Tarefas                                         #
    # ------------------------------------------------------------------ #

    def _load_tasks(self) -> list[dict]:
        raw = self._settings.value("tasksList", "", str)
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, list):
                return []
            valid: list[dict] = []
            for item in parsed:
                if isinstance(item, dict) and str(item.get("text", "")).strip():
                    valid.append(
                        {
                            "id": str(item.get("id") or uuid.uuid4().hex[:10]),
                            "text": str(item["text"]).strip(),
                            "done": bool(item.get("done", False)),
                        }
                    )
            return valid
        except (ValueError, TypeError):
            return []

    def _save_tasks(self) -> None:
        self._settings.setValue("tasksList", json.dumps(self._tasks, ensure_ascii=False))
        self.tasksChanged.emit()

    def tasks(self) -> list[dict]:
        return [dict(t) for t in self._tasks]

    def focus_task_input(self) -> None:
        self.task_input.setFocus()
        self.task_input.selectAll()

    def _on_add_task_submitted(self) -> None:
        text = self.task_input.text().strip()
        if not text:
            return
        self.task_input.clear()
        self.add_task(text)

    def add_task(self, text: str, done: bool = False) -> dict | None:
        clean = text.strip()
        if not clean:
            return None
        task = {
            "id": uuid.uuid4().hex[:10],
            "text": clean,
            "done": bool(done),
        }
        self._tasks.append(task)
        self._save_tasks()
        self._rebuild_tasks_ui(select_id=task["id"])
        return dict(task)

    def toggle_task(self, task_id: str) -> None:
        for task in self._tasks:
            if task["id"] == task_id:
                task["done"] = not task["done"]
                self._save_tasks()
                self._rebuild_tasks_ui(select_id=task_id)
                return

    def rename_task(self, task_id: str, new_text: str) -> None:
        clean = new_text.strip()
        if not clean:
            return
        for task in self._tasks:
            if task["id"] == task_id:
                task["text"] = clean
                self._save_tasks()
                self._rebuild_tasks_ui(select_id=task_id)
                return

    def delete_task(self, task_id: str) -> None:
        before = len(self._tasks)
        self._tasks = [t for t in self._tasks if t["id"] != task_id]
        if len(self._tasks) != before:
            self._save_tasks()
            self._rebuild_tasks_ui()

    def move_task(self, task_id: str, delta: int) -> None:
        idx = next((i for i, t in enumerate(self._tasks) if t["id"] == task_id), -1)
        if idx < 0:
            return
        new_idx = max(0, min(len(self._tasks) - 1, idx + delta))
        if new_idx == idx:
            return
        task = self._tasks.pop(idx)
        self._tasks.insert(new_idx, task)
        self._save_tasks()
        self._rebuild_tasks_ui(select_id=task_id)

    def clear_completed_tasks(self) -> None:
        remaining = [t for t in self._tasks if not t["done"]]
        if len(remaining) != len(self._tasks):
            self._tasks = remaining
            self._save_tasks()
            self._rebuild_tasks_ui()

    def _rebuild_tasks_ui(self, select_id: str | None = None) -> None:
        current_id = select_id
        if current_id is None and self.task_list.currentItem() is not None:
            current_id = self.task_list.currentItem().data(TASK_ID_ROLE)

        scroll = self.task_list.verticalScrollBar().value()
        self.task_list.clear()

        # Exibe pendentes primeiro e concluídas abaixo, preservando a ordem relativa
        ordered = [t for t in self._tasks if not t["done"]] + [
            t for t in self._tasks if t["done"]
        ]

        for task in ordered:
            item = QListWidgetItem(self.task_list)
            item.setData(TASK_ID_ROLE, task["id"])
            row = _TaskRowWidget(
                task_id=task["id"],
                text=task["text"],
                done=task["done"],
                palette=self._palette,
                parent=self.task_list,
            )
            row.toggled.connect(self.toggle_task)
            row.renamed.connect(self.rename_task)
            row.deleted.connect(self.delete_task)
            item.setSizeHint(QSize(0, max(30, row.sizeHint().height())))
            self.task_list.addItem(item)
            self.task_list.setItemWidget(item, row)
            if current_id and task["id"] == current_id:
                self.task_list.setCurrentItem(item)

        self.task_list.verticalScrollBar().setValue(scroll)

        total = len(self._tasks)
        done_count = sum(1 for t in self._tasks if t["done"])
        self.tasks_badge.setText(f"{done_count}/{total}")
        self.clear_done_btn.setEnabled(done_count > 0)
        self.empty_tasks_label.setVisible(total == 0)

    def _show_task_context_menu(self, pos) -> None:
        item = self.task_list.itemAt(pos)
        menu = QMenu(self)

        if item is not None:
            task_id = item.data(TASK_ID_ROLE)
            task = next((t for t in self._tasks if t["id"] == task_id), None)
            row = self.task_list.itemWidget(item)
            if task is not None:
                toggle_label = "Reabrir tarefa" if task["done"] else "Marcar como concluída"
                toggle_act = menu.addAction(
                    self._icon("check_square" if not task["done"] else "square"),
                    toggle_label,
                )
                toggle_act.triggered.connect(lambda: self.toggle_task(task_id))

                if isinstance(row, _TaskRowWidget):
                    edit_act = menu.addAction(self._icon("pencil"), "Editar tarefa")
                    edit_act.setShortcut("F2")
                    edit_act.triggered.connect(row.start_edit)

                menu.addSeparator()
                up_act = menu.addAction(self._icon("chevron_up"), "Mover para cima")
                up_act.triggered.connect(lambda: self.move_task(task_id, -1))
                down_act = menu.addAction(self._icon("chevron_down"), "Mover para baixo")
                down_act.triggered.connect(lambda: self.move_task(task_id, +1))

                menu.addSeparator()
                del_act = menu.addAction(self._icon("trash"), "Excluir tarefa")
                del_act.setShortcut("Del")
                del_act.triggered.connect(lambda: self.delete_task(task_id))

        if any(t["done"] for t in self._tasks):
            if not menu.isEmpty():
                menu.addSeparator()
            clear_act = menu.addAction(self._icon("trash"), "Limpar tarefas concluídas")
            clear_act.triggered.connect(self.clear_completed_tasks)

        if not menu.isEmpty():
            menu.exec(self.task_list.viewport().mapToGlobal(pos))

    def eventFilter(self, obj, event) -> bool:
        if obj is self.task_list and event.type() == QEvent.Type.KeyPress:
            item = self.task_list.currentItem()
            if item is not None:
                task_id = item.data(TASK_ID_ROLE)
                key = event.key()
                if key == Qt.Key.Key_Space:
                    self.toggle_task(task_id)
                    return True
                if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                    self.delete_task(task_id)
                    return True
                if key == Qt.Key.Key_F2:
                    row = self.task_list.itemWidget(item)
                    if isinstance(row, _TaskRowWidget):
                        row.start_edit()
                    return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------ #
    # Tema                                                               #
    # ------------------------------------------------------------------ #

    def _icon(self, name: str):
        color = self._palette.muted if self._palette else "#8f8e8a"
        return icons.icon(name, color)

    def apply_theme(self, p: Palette) -> None:
        self._palette = p
        self.reset_cycles_btn.setIcon(icons.icon("rotate_ccw", p.muted))
        self.minus_min_btn.setIcon(icons.icon("minus", p.muted))
        self.plus_min_btn.setIcon(icons.icon("plus", p.muted))
        self.reset_btn.setIcon(icons.icon("rotate_ccw", p.muted))
        self.skip_btn.setIcon(icons.icon("skip_forward", p.muted))
        self.add_task_btn.setIcon(icons.icon("plus", p.muted))
        self.clear_done_btn.setIcon(icons.icon("trash", p.muted))
        self._update_pomodoro_ui()
        for i in range(self.task_list.count()):
            item = self.task_list.item(i)
            row = self.task_list.itemWidget(item)
            if isinstance(row, _TaskRowWidget):
                row.apply_theme(p)
