"""Windows-bestandskeuzes blijven op de hoofdthread van Tk."""

import os
import sys
import tkinter as tk
from collections.abc import Callable
from concurrent.futures import Future
from hashlib import sha256
from pathlib import Path
from queue import Empty, Queue
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Literal
from tkinter import filedialog, messagebox


def choose_path(
    dialog: Callable[..., str],
    kind: Literal["open", "save", "directory"],
    *,
    title: str,
    initialdir: Path | None = None,
    preferred: Path | None = None,
    key: str | None = None,
    **options: object,
) -> str:
    """Onthoud de map van een bevestigde keuze per dialoog."""
    identity = sha256(f"{kind}:{key or title}".encode()).hexdigest()[:20]
    preference = (
        Path(os.getenv("LOCALAPPDATA") or Path.home())
        / "Waterlagen"
        / "dialogen"
        / f"{identity}.txt"
    )
    try:
        remembered = Path(preference.read_text(encoding="utf-8"))
        if remembered.is_absolute() and remembered.is_dir():
            initialdir = remembered
    except (OSError, ValueError):
        pass
    if preferred is not None and preferred.is_dir():
        initialdir = preferred

    selected = dialog(title=title, initialdir=initialdir, **options)
    if selected:
        path = Path(selected)
        directory = path if kind == "directory" else path.parent
        temporary = None
        try:
            preference.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=preference.parent, delete=False) as file:
                temporary = Path(file.name)
                file.write(str(directory.absolute()).encode("utf-8"))
            temporary.replace(preference)
        except OSError:
            pass
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
    return selected


def create_run_window() -> tk.Tk:
    """Gebruik het Waterlagen-logo voor het venster en de bijbehorende dialogen."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Waterlagen.Runmaker"
        )
    root = tk.Tk()
    assets = Path(__file__).with_name("web")
    if sys.platform == "win32":
        icon = str(assets / "waterlagen.ico")
        root.iconbitmap(default=icon)
        root.iconbitmap(icon)
    else:
        from .window import _scaled_image

        root.iconphoto(True, _scaled_image(assets / "favicon.png", 48, root))
    return root


class NativeDialogs:
    """Laat HTTP-verzoeken veilig een lokaal bestandsvenster openen."""

    def __init__(self, root: tk.Tk, project: Path) -> None:
        self.root = root
        self.project = project
        self.pending: Queue[tuple[Callable[[], str], Future[str]]] = Queue()
        self._dialog_lock = Lock()
        root.after(50, self._poll)

    def _poll(self) -> None:
        try:
            action, result = self.pending.get_nowait()
        except Empty:
            pass
        else:
            try:
                result.set_result(action())
            except Exception as error:  # noqa: BLE001 - forward failures to the HTTP caller
                result.set_exception(error)
        self.root.after(50, self._poll)

    def _call(self, action: Callable[[], str]) -> str:
        if not self._dialog_lock.acquire(blocking=False):
            raise ValueError("Sluit eerst het geopende Waterlagen-venster.")
        try:
            result: Future[str] = Future()
            self.pending.put((action, result))
            return result.result()
        finally:
            self._dialog_lock.release()

    def _file_dialog(self, action: Callable[[tk.Toplevel], str]) -> str:
        """Geef de dialoog focus via een onzichtbaar, gemapt venster."""
        owner = tk.Toplevel(self.root)
        try:
            if sys.platform == "win32":
                owner.attributes("-toolwindow", True)
            owner.geometry("1x1+0+0")
            owner.attributes("-alpha", 0)
            owner.attributes("-topmost", True)
            owner.update_idletasks()
            owner.lift()
            owner.focus_force()
            return action(owner)
        finally:
            owner.destroy()

    def open(
        self, title: str, pattern: str, *, initialdir: Path | None = None
    ) -> Path | None:
        value = self._call(
            lambda: self._file_dialog(
                lambda owner: choose_path(
                    filedialog.askopenfilename,
                    "open",
                    parent=owner,
                    title=title,
                    initialdir=self.project,
                    preferred=initialdir,
                    filetypes=[
                        ("; ".join(pattern.split()), pattern),
                        ("Alle bestanden", "*"),
                    ],
                ),
            )
        )
        return Path(value).resolve() if value else None

    def save(
        self, title: str, suffix: str, name: str, *, confirmoverwrite: bool = True
    ) -> Path | None:
        file_type = {
            ".bat": "Batchbestand (*.bat)",
            ".gpkg": "GeoPackage",
        }.get(suffix, title)
        value = self._call(
            lambda: self._file_dialog(
                lambda owner: choose_path(
                    filedialog.asksaveasfilename,
                    "save",
                    parent=owner,
                    title=title,
                    initialdir=self.project,
                    initialfile=name,
                    defaultextension=suffix,
                    filetypes=[(file_type, "*" + suffix)],
                    confirmoverwrite=confirmoverwrite,
                ),
            )
        )
        return Path(value).resolve() if value else None

    def confirm(self, title: str, message: str, *, detail: str) -> bool:
        answer = self._call(
            lambda: self._file_dialog(
                lambda owner: messagebox.askquestion(
                    title,
                    message,
                    detail=detail,
                    default=messagebox.NO,
                    parent=owner,
                )
            )
        )
        return answer == messagebox.YES

    def directory(
        self,
        title: str,
        *,
        initialdir: Path | None = None,
        fallback: Path | None = None,
    ) -> Path | None:
        value = self._call(
            lambda: self._file_dialog(
                lambda owner: choose_path(
                    filedialog.askdirectory,
                    "directory",
                    parent=owner,
                    title=title,
                    initialdir=fallback or self.project,
                    preferred=initialdir,
                ),
            )
        )
        return Path(value).resolve() if value else None

    def brandlagen(self, path: str) -> str:
        from .brandlagen import open_options

        def edit(owner: tk.Toplevel) -> str:
            variable = tk.StringVar(master=owner, value=path)
            open_options(owner, variable)
            window = next(
                child
                for child in owner.winfo_children()
                if isinstance(child, tk.Toplevel)
            )
            window.attributes("-topmost", True)
            window.update_idletasks()
            window.lift()
            window.focus_force()
            owner.wait_window(window)
            return variable.get()

        return self._call(lambda: self._file_dialog(edit))
