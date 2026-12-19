"""Load and validate collection configuration and local roots."""

import tomllib
from pathlib import Path
from urllib.parse import urlsplit


def catalog_location(value, directory):
    """Preserve HTTPS URLs; resolve local catalog paths relative to the config."""
    url = urlsplit(value)
    if url.scheme:
        if url.scheme != "https" or not url.hostname:
            raise ValueError("catalog URL must use HTTPS and include a hostname")
        if not url.path.endswith(".csv.gz"):
            raise ValueError("catalog URL must point to a .csv.gz file")
        return url.geturl()
    path = directory / Path(value).expanduser()
    if not path.name.endswith((".csv", ".csv.gz")):
        raise ValueError("catalog must be a local .csv or .csv.gz file or HTTPS .csv.gz URL")
    return path.absolute()


def _read_config(filename):
    config_path = Path(filename).resolve()
    if config_path.suffix != ".toml":
        raise ValueError("config must be a .toml file")
    with config_path.open("rb") as stream:
        config = tomllib.load(stream)
    collections = config.get("collections") if isinstance(config, dict) else None
    if not isinstance(collections, dict) or not collections:
        raise ValueError("configuration requires a non-empty collections mapping")
    return config_path, collections


def load_config(filename, selected, build, *, resolve_roots=True):
    config_path, collections = _read_config(filename)
    if selected:
        unknown = set(selected) - collections.keys()
        if unknown:
            raise ValueError(f"unknown collections: {', '.join(sorted(unknown))}")
    result = []
    for name, values in collections.items():
        if selected and name not in selected:
            continue
        if not isinstance(name, str) or not isinstance(values, dict):
            raise ValueError("each collection must have a string name and a mapping")
        paths = {}
        for key in ("catalog", "target", "source") if build else ("catalog", "target"):
            value = values.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name}: {key} must be a non-empty string")
            if key == "catalog":
                paths[key] = catalog_location(value, config_path.parent)
            else:
                path = config_path.parent / Path(value).expanduser()
                paths[key] = path.resolve() if resolve_roots else path.absolute()
        if build and paths["source"] == paths["target"]:
            raise ValueError(f"{name}: source and target must be different directories")
        result.append((name, paths))
    return result


def catalog_update_options(config=None, collection=None, **overrides):
    """Resolve update defaults from one collection; explicit CLI paths use cwd."""
    options = {}
    if config is not None:
        if not collection:
            raise ValueError("update-catalog --config requires --collection")
        config_path, collections = _read_config(config)
        if collection not in collections:
            raise ValueError(f"unknown collection: {collection}")
        values = collections[collection]
        if not isinstance(values, dict):
            raise ValueError(f"{collection}: collection must be a mapping")
        for option, field in (
            ("catalog", "source_catalog"),
            ("output", "catalog"),
            ("source", "source"),
            ("mip_era", "mip_era"),
        ):
            value = values.get(field)
            if overrides.get(option) is not None:
                continue
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"{collection}: {field} must be a non-empty string for catalog updates"
                )
            if option in {"catalog", "output"}:
                value = catalog_location(value, config_path.parent)
                if option == "output" and not isinstance(value, Path):
                    raise ValueError(
                        f"{collection}: catalog must be a local output path for updates"
                    )
            elif option == "source":
                value = (config_path.parent / Path(value).expanduser()).absolute()
            options[option] = value
    elif collection is not None:
        raise ValueError("update-catalog --collection requires --config")
    options.update({key: value for key, value in overrides.items() if value is not None})
    missing = [key for key in ("catalog", "source", "output", "mip_era") if key not in options]
    if missing:
        flags = ", ".join(f"--{key.replace('_', '-')}" for key in missing)
        raise ValueError(f"provide --config and --collection, or explicit {flags}")
    return options


def clean_options(config=None, collection=None, target=None):
    """Resolve literal cleanup rules without loading or requiring a catalog."""
    rules = {"directory_names": ["latest"], "file_suffixes": [".paths.txt"]}
    if config is not None:
        config_path = Path(config).resolve()
        if config_path.suffix != ".toml":
            raise ValueError("config must be a .toml file")
        with config_path.open("rb") as stream:
            document = tomllib.load(stream)
        settings = [document.get("clean", {})]
        if collection is not None:
            collections = document.get("collections", {})
            values = collections.get(collection) if isinstance(collections, dict) else None
            if not isinstance(values, dict):
                raise ValueError(f"unknown or invalid collection: {collection}")
            settings.append(values.get("clean", {}))
            if target is None:
                value = values.get("target")
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{collection}: target must be a non-empty string")
                target = config_path.parent / Path(value).expanduser()
        for settings_table in settings:
            if not isinstance(settings_table, dict) or set(settings_table) - rules.keys():
                raise ValueError("clean requires directory_names and/or file_suffixes arrays")
            rules.update(settings_table)
    elif collection is not None:
        raise ValueError("clean --collection requires --config")
    if target is None:
        raise ValueError("clean requires --target or --config and --collection")
    for key, values in rules.items():
        if not isinstance(values, list) or any(
            not isinstance(value, str)
            or not value.strip()
            or value in {".", ".."}
            or any(char in value for char in "/\\\x00*?[]")
            or (key == "file_suffixes" and not value.startswith("."))
            for value in values
        ):
            raise ValueError(
                f"clean {key} must contain literal names/suffixes without paths or globs"
            )
    return Path(target).expanduser().absolute(), rules


def inventory_target(config=None, collection=None, target=None, *, command="inventory"):
    """Select a target without resolving or inspecting the data filesystem."""
    if config is not None:
        if not collection:
            raise ValueError(f"{command} --config requires --collection")
        config_path, collections = _read_config(config)
        values = collections.get(collection)
        if not isinstance(values, dict):
            raise ValueError(f"unknown or invalid collection: {collection}")
        if target is None:
            value = values.get("target")
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{collection}: target must be a non-empty string")
            target = config_path.parent / Path(value).expanduser()
    elif collection is not None:
        raise ValueError(f"{command} --collection requires --config")
    if target is None:
        raise ValueError(f"{command} requires --target or --config and --collection")
    target = Path(target).expanduser().absolute()
    if target == Path(target.anchor) or ".." in target.parts:
        raise ValueError(f"{command} target must be a subtree without traversal components")
    if any(char in str(target) for char in "*?[]\x00"):
        raise ValueError(f"{command} target must not contain glob characters or NUL")
    return target


def build_catalog_options(config=None, collection=None, target=None, template=None):
    """Use a collection's target as inventory root and catalog as metadata template."""
    root = inventory_target(config, collection, target)
    if template is None:
        if config is None:
            raise ValueError("build-catalog requires --template or --config and --collection")
        config_path, collections = _read_config(config)
        template = collections[collection].get("catalog")
        if not isinstance(template, str) or not template.strip():
            raise ValueError(f"{collection}: catalog must be a non-empty string")
        template = catalog_location(template, config_path.parent)
    else:
        template = catalog_location(str(template), Path.cwd())
    return root, template


def check_options(config, collection, target, catalog):
    root = inventory_target(config, collection, target, command="check")
    directory = Path.cwd()
    if catalog is None and config is not None:
        filename, collections = _read_config(config)
        values = collections[collection]
        directory = filename.parent
        catalog = values.get("check_catalog", values.get("catalog"))
    if not isinstance(catalog, str) or not catalog.strip():
        raise ValueError("check requires --catalog or a configured catalog")
    return root, catalog_location(catalog, directory)
