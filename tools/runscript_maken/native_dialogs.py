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
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Literal


def _preference_file(key: str) -> Path:
    identity = sha256(key.encode()).hexdigest()[:20]
    return (
        Path(os.getenv("LOCALAPPDATA") or Path.home())
        / "Waterlagen"
        / "dialogen"
        / f"{identity}.txt"
    )


def last_directory(key: str) -> Path | None:
    """Lees een eerder gekozen map als die nog bestaat."""
    preference = _preference_file(key)
    try:
        remembered = Path(preference.read_text(encoding="utf-8"))
        if remembered.is_absolute() and remembered.is_dir():
            return remembered
    except (OSError, ValueError):
        pass
    return None


def last_file(key: str) -> Path | None:
    """Lees het laatst gekozen bestand als het nog bestaat."""
    try:
        path = Path(_preference_file(key).read_text(encoding="utf-8"))
        return path if path.is_absolute() and path.is_file() else None
    except (OSError, ValueError):
        return None


def remember_directory(key: str, directory: Path) -> None:
    """Bewaar een map voor de volgende sessie."""
    preference = _preference_file(key)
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
    identity = f"{kind}:{key or title}"
    initialdir = last_directory(identity) or initialdir
    if preferred is not None and preferred.is_dir():
        initialdir = preferred

    selected = dialog(title=title, initialdir=initialdir, **options)
    if selected:
        path = Path(selected)
        directory = path if kind == "directory" else path.parent
        remember_directory(identity, directory)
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


class _WaterDistributionPicker(simpledialog.Dialog):
    """Selecteer een puntenbestand of een FileGDB-map in hetzelfde venster."""

    def __init__(self, parent, title, initialdir):
        self.folder = Path(initialdir or Path.home())
        super().__init__(parent, title)

    def body(self, master):
        master.columnconfigure(0, weight=1)
        master.rowconfigure(2, weight=1)
        self.path = ttk.Entry(master, width=70)
        self.path.grid(row=0, column=0, sticky="ew")
        ttk.Button(
            master, text="Map omhoog", command=lambda: self.browse(self.folder.parent)
        ).grid(row=0, column=1)
        ttk.Label(
            master, text="Shapefile (.shp), FileGDB (.gdb) of GeoPackage (.gpkg)"
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=6)
        self.items = ttk.Treeview(
            master,
            columns=("type",),
            show="tree headings",
            selectmode="browse",
            height=14,
        )
        self.items.heading("#0", text="Naam")
        self.items.heading("type", text="Type")
        self.items.column("#0", width=360)
        self.items.column("type", width=100, stretch=False)
        self.items.grid(row=2, column=0, columnspan=2, sticky="nsew")
        scroll = ttk.Scrollbar(master, command=self.items.yview)
        scroll.grid(row=2, column=2, sticky="ns")
        self.items.configure(yscrollcommand=scroll.set)
        self.items.bind("<<TreeviewSelect>>", self.select)
        self.items.bind("<Double-1>", self.ok)
        self.browse(self.folder)
        return self.path

    def buttonbox(self):
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=8, pady=6)
        ttk.Button(bar, text="Openen", command=self.ok).pack(side="right")
        ttk.Button(bar, text="Annuleren", command=self.cancel).pack(
            side="right", padx=6
        )
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def browse(self, folder):
        try:
            entries = []
            for item in folder.iterdir():
                if item.is_dir():
                    kind = "FileGDB" if item.suffix.lower() == ".gdb" else "Map"
                else:
                    kind = {".shp": "Shapefile", ".gpkg": "GeoPackage"}.get(
                        item.suffix.lower()
                    )
                if kind:
                    entries.append((kind != "Map", item.name.casefold(), item, kind))
        except OSError as error:
            messagebox.showerror("Map openen", str(error), parent=self)
            return
        self.folder = folder
        self.path.delete(0, tk.END)
        self.path.insert(0, str(folder))
        self.items.delete(*self.items.get_children())
        for _, _, item, kind in sorted(entries):
            self.items.insert("", "end", iid=item.name, text=item.name, values=(kind,))

    def select(self, event):
        selected = self.items.selection()
        if selected:
            self.path.delete(0, tk.END)
            self.path.insert(0, str(self.folder / selected[0]))

    def validate(self):
        item = self.folder / Path(self.path.get().strip().strip('"')).expanduser()
        if item.is_dir():
            if item.suffix.lower() == ".gdb":
                return True
            self.browse(item)
        elif item.is_file() and item.suffix.lower() in {".shp", ".gpkg"}:
            return True
        else:
            messagebox.showerror(
                "Bestand kiezen",
                "Kies een .shp-bestand, een .gdb-map of een .gpkg-bestand.",
                parent=self,
            )
        return False

    def apply(self):
        self.result = str(
            self.folder / Path(self.path.get().strip().strip('"')).expanduser()
        )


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

    def datastore_profile(self) -> Path | None:
        """Kies een productieprofiel op de Tk-hoofdthread."""
        import gc

        from .datastore_window import choose_profile

        def choose() -> str:
            path = choose_profile(self.project, master=self.root)
            gc.collect()
            return str(path) if path is not None else ""

        selected = self._call(choose)
        return Path(selected).resolve() if selected else None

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

    def water_distribution(self) -> Path | None:
        """Open dezelfde bestandskiezer voor SHP, GDB en GPKG."""
        if sys.platform == "win32":
            from .windows_dataset_dialog import choose_dataset
        else:

            def choose_dataset(**options):
                return _WaterDistributionPicker(**options).result

        value = self._call(
            lambda: self._file_dialog(
                lambda owner: choose_path(
                    choose_dataset,
                    "open",
                    parent=owner,
                    title="Bestand kiezen",
                    initialdir=self.project,
                    key="waterverdeling",
                )
            )
        )
        return Path(value).resolve() if value else None

    def save(
        self,
        title: str,
        suffix: str,
        name: str,
        *,
        confirmoverwrite: bool = True,
        initialdir: Path | None = None,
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
                    preferred=initialdir,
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
