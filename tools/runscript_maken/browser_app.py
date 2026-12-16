"""Verbind het kaartvenster met de bestaande Pixi-opdrachten."""

import os
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from subprocess import Popen
from threading import Lock
from typing import TYPE_CHECKING, cast

from waterlagen._filesystem import replace_file
from waterlagen.ahn.dekking import AHNVersion
from waterlagen.ahn.dekkingsrapport import CoverageReport, read_report, save_report
from waterlagen.areas import (
    area_file_layers,
    area_from_bounds,
    area_from_file,
    parse_authority_codes,
)
from waterlagen.datastore import DataStore
from waterlagen.settings import settings

from .ahn_preview import CoveragePreview, summary
from .map_data import map_boundaries, map_feature, save_polygon
from .script import build_batch_script, save_script
from .waterlagen import (
    AUTHORITIES,
    LAYER_HELP,
    LAYERS,
    RunSettings,
    _existing_layers,
    _scope,
    _start_code_update,
    _validate,
    _window_commands,
    available_layers,
)
from .waterlagen_options import (
    CLASSIFICATION_FLAGS,
    EXTRA_OPTIONS,
    OptionValue,
    validate_option_path,
)
from .waterlagen_runfile import production_commands, runfile_commands

if TYPE_CHECKING:
    from .native_dialogs import NativeDialogs
    from .publication import PublicationApplication


def area_arguments(values: dict, *, validate_file: bool = True) -> tuple[str, ...]:
    """Lees uitsluitend de gebiedskeuze, onafhankelijk van overige formuliervelden."""
    mode = values.get("mode")
    if mode == "authorities":
        selected = values.get("authorities", [])
        if not selected:
            raise ValueError("Kies minstens één waterschap.")
        codes = parse_authority_codes(",".join(selected))
        if not set(codes).issubset(AUTHORITIES.values()):
            raise ValueError("Kies een geldig waterschap.")
        area = ("--waterbeheercode", ",".join(codes))
    elif mode == "country":
        area = ("--area", "nederland")
    elif mode == "bounds":
        bounds = values.get("bounds", [])
        area_from_bounds(bounds)
        area = ("--bounds", *(str(value) for value in bounds))
    elif mode in {"file", "draw"}:
        if mode == "draw" and not values.get("drawing_saved"):
            raise ValueError("Sla de getekende polygoon eerst op als GeoPackage.")
        path = Path(values.get("area_file", "")).resolve()
        layer = values.get("area_layer", "")
        if validate_file:
            area_from_file(path, layer=layer)
        area = ("--area-file", str(path), "--area-layer", layer)
    else:
        raise ValueError("Kies een gebied.")
    return area


def run_settings(values: dict) -> RunSettings:
    """Controleer formulierkeuzes vóór het maken van een commando."""
    area = area_arguments(values)
    requested = values.get("layers", [])
    if any(layer not in LAYERS for layer in requested):
        raise ValueError("Onbekende basislaag.")
    layers = tuple(layer for layer in LAYERS if layer in requested)
    try:
        workers = int(str(values.get("workers", 8)))
    except ValueError:
        raise ValueError("Vul voor workers een geheel getal in.") from None
    choices = tuple(
        OptionValue(**item)
        for item in values.get("extra_options", [])
        if item.get("layer") in layers
        and not (
            item["layer"] == "afwateringseenheden"
            and item["flag"] in CLASSIFICATION_FLAGS
        )
    )
    options = RunSettings(
        layers,
        area,
        str(values.get("run_id", "")).strip(),
        workers,
        refresh_sources=bool(values.get("refresh_sources")),
        debug=bool(values.get("debug")),
        extra_options=choices,
        offline=bool(values.get("offline")),
        ahn_coverage_report=Path(values["ahn_coverage_report"]).resolve()
        if values.get("ahn_coverage_report")
        else None,
        download_root=Path(values["download_root"]).resolve()
        if values.get("download_root")
        else None,
        datastore_file=Path(os.environ["WATERLAGEN_DATASTORE"])
        if os.getenv("WATERLAGEN_DATASTORE")
        else None,
        output_root=Path(values["output_root"]).resolve()
        if values.get("output_root")
        else None,
    )
    _validate(options)
    return options


def form_values(run: RunSettings) -> dict:
    """Zet een bestaande run terug in de zichtbare formuliervelden."""
    flag, *arguments = run.area_arguments
    mode = {
        "--waterbeheercode": "authorities",
        "--area": "country",
        "--bounds": "bounds",
        "--area-file": "file",
    }[flag]
    return {
        "mode": mode,
        "authorities": arguments[0].split(",") if mode == "authorities" else [],
        "bounds": arguments if mode == "bounds" else [],
        "area_file": arguments[0] if mode == "file" else "",
        "area_layer": arguments[2] if mode == "file" else "",
        "layers": run.layers,
        "run_id": run.run_id,
        "download_root": str(run.download_root) if run.download_root else "",
        "output_root": str(run.output_root) if run.output_root else "",
        "workers": run.workers,
        "refresh_sources": run.refresh_sources,
        "offline": run.offline,
        "ahn_coverage_report": str(run.ahn_coverage_report)
        if run.ahn_coverage_report
        else "",
        "debug": run.debug,
        "run_mode": "overwrite" if run.overwrite else "resume",
        "extra_options": [asdict(item) for item in run.extra_options],
    }


class RunApplication:
    """Domeinfuncties voor het lokale kaartvenster, zonder eigen productielogica."""

    def __init__(self, project: Path, dialogs: "NativeDialogs") -> None:
        self.project = project
        self.dialogs = dialogs
        self.boundaries = None
        self.startup_message = "Gebiedsgrenzen opzoeken in de datastore…"
        self.coverage = CoveragePreview()
        self.upstream_map = None
        self.discharge_workspace = None
        self._upstream_lock = Lock()
        self.waterverdeling_original: Path | None = None
        self.waterverdeling_lock = Lock()
        self._production_roots: set[Path] = set()
        self._production_windows: list[Popen] = []
        self.drainage_starts: dict[Path, Popen] = {}
        self.production_profile_selected = True
        self._profile_lock = Lock()
        self._publication_app: PublicationApplication | None = None

    def _production_profile(self) -> bool:
        with self._profile_lock:
            if not self.production_profile_selected:
                path = self.dialogs.datastore_profile()
                if path is None:
                    return False
                os.environ["WATERLAGEN_DATASTORE"] = str(path)
                self.production_profile_selected = True
            return True

    def _has_publication(self) -> bool:
        return (
            os.getenv("PIXI_ENVIRONMENT_NAME") != "afwateringseenheden"
            and "dem" in available_layers()
        )

    def bootstrap(self) -> dict:
        if self.boundaries is None:
            self.boundaries = map_boundaries(
                {code: name for name, code in AUTHORITIES.items()},
                self._startup_progress,
            )
        layers = available_layers()
        if (
            os.getenv("PIXI_ENVIRONMENT_NAME") == "afwateringseenheden"
            and "afwateringseenheden" in layers
        ):
            layers = {"afwateringseenheden": layers["afwateringseenheden"]}
        seasons = ()
        scenario_defaults = {}
        if "afwateringseenheden" in layers:
            from afwateringseenheden.management_input import (
                CUSTOM_SCENARIO_LOAD,
                RUN_SCENARIOS,
                SEASONS,
            )

            seasons = SEASONS
            scenario_defaults = {
                "standard": [
                    {"code": code, "label": label, "mmd": mmd, "factor": factor}
                    for code, (label, mmd, factor) in RUN_SCENARIOS.items()
                ],
                "custom": {
                    "mmd": CUSTOM_SCENARIO_LOAD[0],
                    "factor": CUSTOM_SCENARIO_LOAD[1],
                },
            }
        return {
            "distribution_scenarios": seasons,
            "scenario_defaults": scenario_defaults,
            "default_output_root": str(DataStore().processed_data_dir),
            **self.boundaries,
            "layers": list(layers.items()),
            "project": str(self.project),
            "crs": str(settings.crs),
            "run_id": datetime.now().strftime("proef-%Y%m%d-%H%M%S"),
            "options": {
                layer: [{**asdict(option), "url": option.help.url} for option in items]
                for layer, items in EXTRA_OPTIONS.items()
            },
            "layer_help": {
                layer: {"summary": help.summary, "url": help.url}
                for layer, help in LAYER_HELP.items()
            },
        }

    def _startup_progress(self, message: str) -> None:
        self.startup_message = message

    def _command_options(
        self, values: dict, *, runmaker: bool = False
    ) -> tuple[RunSettings, CoverageReport | None]:
        options = run_settings(values)
        fixed = _fixed_ahn(options)
        report = None
        if fixed is not None:
            report = self.coverage.selected(
                options, fixed, values.get("ahn_coverage_result")
            )
        existing = _existing_layers(options, runmaker=runmaker)
        if runmaker and any(
            not (
                options.results_directory
                / layer
                / _scope(options.area_arguments)
                / options.run_id
                / "run.json"
            ).is_file()
            for layer in existing
        ):
            raise ValueError("De runmap bevat geen run.json. Kies een vrije runnaam.")
        if existing and values.get("run_mode") not in {"resume", "overwrite"}:
            raise ValueError("Deze run bestaat al. Kies hervatten of overschrijven.")
        options = replace(
            options,
            resume=bool(existing) and values.get("run_mode") == "resume",
            overwrite=bool(existing) and values.get("run_mode") == "overwrite",
        )
        _validate(options)
        return options, report

    def commands(self, values: dict, *, runmaker: bool = False) -> list[str]:
        options, report = self._command_options(values, runmaker=runmaker)
        if report is not None and values.get("ahn_coverage_result"):
            options = replace(options, ahn_coverage_report=Path(report.filename))
        return _window_commands(options, self.project, runmaker=runmaker)

    def dispatch(self, action: str, values: dict) -> dict:
        if action == "workspaces":
            return {
                "publication": self._has_publication(),
                "profile": os.getenv("WATERLAGEN_DATASTORE", "")
                if self.production_profile_selected
                else "",
            }
        if action == "production-profile":
            return {
                "cancelled": not self._production_profile(),
                "profile": os.getenv("WATERLAGEN_DATASTORE", ""),
            }
        if action.startswith("publication-") and self._has_publication():
            from .publication import PublicationApplication

            if self._publication_app is None:
                self._publication_app = PublicationApplication(
                    self.project, self.dialogs
                )
            return self._publication_app.dispatch(
                action.removeprefix("publication-"), values
            )
        if action == "drainage-design-settings":
            store = DataStore()
            return {
                "datastore": os.environ.get("WATERLAGEN_DATASTORE")
                or str(store.source_data_dir.parent),
                "results_root": str(store.processed_data_dir),
            }
        if action.startswith("drainage-design-"):
            from .drainage_design import dispatch

            return dispatch(self, action.removeprefix("drainage-design-"), values)
        if action in {"distribution-points-open", "distribution-points-save"}:
            if "afwateringseenheden" not in available_layers():
                raise ValueError("Installeer het product afwateringseenheden.")
            from .distribution_points import point_file, save_points

            if action == "distribution-points-open":
                path = self.dialogs.open("Kies waterverdeling.gpkg", "*.gpkg")
                return point_file(path) if path else {"cancelled": True}
            source = Path(values["path"]) if values.get("path") else None
            name = f"{source.stem}-bewerkt.gpkg" if source else "waterverdeling.gpkg"
            target = self.dialogs.save("Bewaar de waterverdeling", ".gpkg", name)
            if not target:
                return {"cancelled": True}
            return save_points(source, target, values["changes"])
        if action in {
            "upstream-run-choose",
            "upstream-run-preview",
            "upstream-run-save",
        }:
            if "afwateringseenheden" not in available_layers():
                raise ValueError("Installeer het product afwateringseenheden.")
            if action == "upstream-run-choose":
                if values["kind"] == "basis":
                    from .upstream_run import (
                        choose_basis_file,
                        recent_basis,
                        remember_basis,
                    )

                    root = DataStore().processed_data_dir
                    path = choose_basis_file(self.dialogs, root, recent_basis(root))
                    if path is not None:
                        remember_basis(root, path)
                else:
                    path = self.dialogs.open("Kies een GeoPackage", "*.gpkg")
                return {"path": str(path)} if path else {"cancelled": True}
            from .upstream_run import upstream_command

            command = upstream_command(self.project, values)
            if action == "upstream-run-preview":
                return {"command": command}
            path = self.dialogs.save(
                "Bovenstroomse run opslaan", ".bat", "bovenstrooms.bat"
            )
            if path is None:
                return {"cancelled": True}
            if path.suffix.lower() != ".bat":
                raise ValueError("Bewaar de run als .bat.")
            with self._upstream_lock:
                process = save_script(
                    build_batch_script([command], self.project),
                    path,
                    self.project,
                    start=bool(values.get("start")),
                    replace_file=replace_file,
                )
                if process is not None:
                    self._production_windows.append(process)
            return {"path": str(path), "started": process is not None}
        if action.startswith("discharge-"):
            if "afwateringseenheden" not in available_layers():
                raise ValueError(
                    "De stationaire afvoerkaart vereist het pakket afwateringseenheden."
                )
            from .discharge_workspace import DischargeWorkspace

            with self._upstream_lock:
                if self.discharge_workspace is None:
                    self.discharge_workspace = DischargeWorkspace(self.dialogs)
                workspace = self.discharge_workspace
            return workspace.dispatch(action.removeprefix("discharge-"), values)
        if action.startswith("upstream-"):
            if "afwateringseenheden" not in available_layers():
                raise ValueError(
                    "Afwateringseenheden is niet geïnstalleerd in deze productieomgeving."
                )
            from .upstream_map import UpstreamMap

            with self._upstream_lock:
                if self.upstream_map is None:
                    self.upstream_map = UpstreamMap(self.project, self.dialogs)
                return self.upstream_map.dispatch(
                    action.removeprefix("upstream-"), values
                )
        if action == "startup_status":
            return {"message": self.startup_message}
        if action == "bootstrap":
            return self.bootstrap()
        if action == "ahn_result":
            import webbrowser

            run = run_settings(values)
            report = (
                run.results_directory
                / "dem"
                / _scope(run.area_arguments)
                / run.run_id
                / "ahn_overzicht.html"
            )
            if not report.is_file():
                raise ValueError("Er is nog geen AHN-overzicht voor deze run.")
            webbrowser.open(report.resolve().as_uri())
            return {}
        if action == "choose_output_root":
            initial = Path(values["current"]) if values.get("current") else None
            path = self.dialogs.directory(
                "Kies de resultatenmap",
                initialdir=initial,
                fallback=DataStore().processed_data_dir,
            )
            return {"path": str(path)} if path else {"cancelled": True}
        if action == "ahn_coverage":
            options = run_settings(values)
            version = _fixed_ahn(options)
            if version is None:
                raise ValueError("Kies een vaste AHN-versie voor de dekkingscontrole.")
            return self.coverage.check(options, version)
        if action == "preview":
            return {"commands": self.commands(values)}
        if action == "dem_landuse":
            from .dem_preview import preview_landuse

            try:
                result = preview_landuse(
                    run_settings(values), values.get("run_mode", "")
                )
            except (ValueError, KeyError, OSError, RuntimeError) as error:
                return {"state": "error", "message": str(error), "path": ""}
            return asdict(result)
        if action == "save":
            store = DataStore()
            layers = set(values.get("layers", []))
            sources = {"bag"} if layers.intersection({"inwoners", "autos"}) else set()
            if "functioneel_landgebruik" in layers:
                sources.update({"bag", "brp", "bgt", "top10nl"})
            for key in sorted(sources):
                explicit = getattr(store, key + "_file")
                if explicit and not explicit.is_file():
                    raise ValueError(
                        f"{key.upper()}-bestand ontbreekt: {explicit}. Kies een ander bestand in de datastore."
                    )
            self._command_options(values)
            path = self.dialogs.save("Run opslaan", ".bat", values["run_id"] + ".bat")
            if path is None:
                return {"cancelled": True}
            if path.suffix.lower() != ".bat":
                raise ValueError("Bewaar de run als .bat.")
            options, report = self._command_options(values)
            if report is not None:
                report_path = save_report(report, path.parent)
                options = replace(options, ahn_coverage_report=report_path)
            commands = _window_commands(options, self.project)
            script = build_batch_script(commands, self.project)
            with self._upstream_lock:
                process = save_script(
                    script,
                    path,
                    self.project,
                    start=bool(values.get("start")),
                    replace_file=replace_file,
                )
                if process is not None:
                    self._production_windows.append(process)
                    self._production_roots.add(options.results_directory)
            return {
                "path": str(path),
                "started": process is not None,
                "logs": [
                    str(
                        options.results_directory
                        / layer
                        / _scope(options.area_arguments)
                        / options.run_id
                        / "productie.log"
                    )
                    for layer in options.layers
                ],
                "ahn_coverage_report": str(options.ahn_coverage_report)
                if options.ahn_coverage_report
                else "",
            }
        if action == "run_load":
            path = self.dialogs.open("Run laden", "*.bat *.ps1")
            if path is None:
                return {"cancelled": True}
            commands = runfile_commands(path)
            if self._has_publication():
                from .publication import read_publication_commands

                publicatie = read_publication_commands(commands, self.project)
                if publicatie is not None:
                    return {"publication": publicatie, "path": str(path)}
            if not self._production_profile():
                return {"cancelled": True}
            if (
                len(commands) == 1
                and commands[0][:2] == ["pixi", "run"]
                and "bovenstrooms" in commands[0][:6]
                and "afwateringseenheden" in available_layers()
            ):
                from .upstream_run import read_upstream_command

                values = read_upstream_command(commands[0], self.project)
                if values is not None:
                    return {"upstream": values, "path": str(path)}
            run = production_commands(commands, path, self.project)
            if run.datastore_file and str(run.datastore_file) != os.getenv(
                "WATERLAGEN_DATASTORE"
            ):
                raise ValueError(
                    f"Open de Runmaker met de datastore van dit script: {run.datastore_file}"
                )
            result = form_values(run)
            if run.ahn_coverage_report is not None:
                result["ahn_coverage"] = summary(read_report(run.ahn_coverage_report))
            result["path"] = str(path)
            return result
        if action == "polygon_file":
            path = self.dialogs.open(
                "Polygoonbestand kiezen", "*.gpkg *.geojson *.json"
            )
            if path is None:
                return {"cancelled": True}
            return {"path": str(path), "layers": area_file_layers(path)}
        if action == "polygon_layer":
            path = Path(values["path"])
            layer = values["layer"]
            return {
                "feature": map_feature(area_from_file(path, layer=layer)),
                "layers": area_file_layers(path),
            }
        if action == "bounds":
            return {"feature": map_feature(area_from_bounds(values["bounds"]))}
        if action == "draw_save":
            # Eerst valideren, daarna laat het opslagvenster de bestemming kiezen.
            coordinates = values["coordinates"]
            from shapely.geometry import Polygon

            polygon = Polygon(coordinates)
            if len(coordinates) < 3 or not polygon.is_valid or polygon.area == 0:
                raise ValueError("Teken een gesloten polygoon zonder kruisende lijnen.")
            path = self.dialogs.save("Gebied opslaan", ".gpkg", "eigen-gebied.gpkg")
            if path is None:
                return {"cancelled": True}
            return {
                "path": str(path),
                "layer": "gebied",
                "feature": save_polygon(coordinates, path),
            }
        if action == "classification_summary":
            from afwateringseenheden.classificatiebron import (
                lees_classificaties,
            )

            source = lees_classificaties(
                Path(values["path"]),
                values["layer"],
                values["field"],
                require_recognized=False,
            )
            classes = source["classificatie"].str.casefold()
            invalid = source.loc[classes.eq(""), "klasse_opmerking"].value_counts()
            return {
                "counts": {
                    label: int(classes.eq(label.casefold()).sum())
                    for label in ("Inlaat", "Doorlaat", "Uitlaat")
                },
                "invalid": [
                    {"reason": reason, "count": int(count)}
                    for reason, count in invalid.items()
                ],
            }
        if (
            action in {"browse", "validate_path"}
            and values.get("flag") == "inlaten-doorlaten"
        ):
            from afwateringseenheden.classificatiebron import puntlagen

            path = (
                self.dialogs.open(
                    "Kies het GeoPackage met inlaten en doorlaten", "*.gpkg"
                )
                if action == "browse"
                else Path(values["path"])
            )
            if path is None:
                return {"cancelled": True}
            try:
                return {"path": str(path), "layers": puntlagen(path)}
            except ValueError as error:
                return {"path": str(path), "error": str(error)}
        if action in {"browse", "validate_path"}:
            option = next(
                (
                    option
                    for option in EXTRA_OPTIONS.get(values.get("layer"), [])
                    if option.flag == values.get("flag")
                ),
                None,
            )
            if option is None or option.kind not in {"file", "directory", "toml"}:
                raise ValueError("Deze optie heeft geen bestandskeuze.")
            if action == "browse":
                path = (
                    self.dialogs.directory(option.label)
                    if option.kind == "directory"
                    else self.dialogs.open(option.label, option.file_pattern)
                )
                if path is None:
                    return {"cancelled": True}
            else:
                path = Path(values["path"])
            try:
                checked = validate_option_path(option, path)
            except ValueError as error:
                return {"path": str(path), "error": str(error)}
            return {"path": str(checked)}
        if action == "update":
            with self._upstream_lock:
                if (
                    self.discharge_workspace is not None
                    and self.discharge_workspace.busy
                ):
                    raise ValueError(
                        "Wacht met code bijwerken. De stationaire afvoerkaart draait nog."
                    )
                analysis = (
                    self.upstream_map.analysis
                    if self.upstream_map is not None
                    else None
                )
                if analysis is not None and analysis.process.poll() is None:
                    raise ValueError(
                        "Wacht met code bijwerken. De bovenstroomse analyse draait nog."
                    )
                self._production_windows = [
                    process
                    for process in self._production_windows
                    if process.poll() is None
                ]
                if self._production_windows:
                    raise ValueError(
                        "Sluit het productievenster zodra de run klaar is en werk de code daarna bij."
                    )
                roots = self._production_roots.copy()
                if values.get("output_root"):
                    roots.add(Path(values["output_root"]))
                return _start_code_update(self.project, tuple(roots))
        raise ValueError("Onbekende opdracht.")


def _fixed_ahn(options: RunSettings) -> AHNVersion | None:
    for item in options.extra_options:
        if (
            item.layer == "dem"
            and item.flag == "ahn-version"
            and item.value in {"4", "5", "6"}
        ):
            return cast(AHNVersion, int(str(item.value)))
    return None
