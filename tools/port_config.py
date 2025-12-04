import os
import json
import argparse
import difflib
from typing import Dict, Any, Optional, List, Tuple
from jsonschema import validate, ValidationError, Draft7Validator
from jsonpath_ng.ext import parse as jsonpath_parse

from migration_engine import MigrationEngine
from migrate_repo import get_architecture, normalize_entity_type

PROCESSED_FILES: Dict[str, str] = {}

def get_schema_path(root_dir: str, architecture: str, entity_type: str, file_path: str) -> Optional[str]:
    schema_dir = os.path.join(root_dir, "validation", architecture, "schemas")
    if entity_type == "medialib_config":
        return os.path.join(schema_dir, "medialib_config_schema.json")
    elif entity_type == "profile":
        return os.path.join(schema_dir, "profile_schema.json")
    else:
        return os.path.join(schema_dir, f"{entity_type}_schema.json")
    return None
    
def remap_path(path: str, linux_root: str, source_root: str) -> str:
    if path.startswith(linux_root):
        return os.path.normpath(path.replace(linux_root, source_root))
    return path
    

def validate_config(config_data: Dict[str, Any], schema_path: Optional[str]):
    if schema_path and os.path.exists(schema_path):
        with open(schema_path, 'r') as f:
            schema = json.load(f)
        validator = Draft7Validator(schema)
        errors = sorted(validator.iter_errors(config_data), key=lambda e: e.path)
        if not errors:
            print("✅ Validation passed against schema.")
        else:
            print("⚠️ Validation completed with issues:")
            for error in errors:
                path = ".".join(str(p) for p in error.path)
                if error.validator in ["minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"]:
                    print(f"  [WARNING] Range issue at '{path}': {error.message}")
                else:
                    print(f"  [ERROR] {error.validator.upper()} at '{path}': {error.message}")
    else:
        print("⚠️ No schema found. Skipping validation.")


def update_references(config_data: Dict[str, Any], old_path: str, new_path: str):
    jsonpath_expr = jsonpath_parse("$..file_path")
    for match in jsonpath_expr.find(config_data):
        if match.value == old_path:
            path_parts = match.path.fields
            ref = config_data
            for part in path_parts[:-1]:
                ref = ref.get(part, {})
            ref[path_parts[-1]] = new_path

def is_basic_array(arr):
    return all(isinstance(x, (int, float, str, bool, type(None))) for x in arr)

def custom_dump(data, filename):
    def _dump(obj, indent_level=0):
        indent = " " * indent_level
        next_indent = " " * (indent_level + 2)

        if isinstance(obj, dict):
            lines = ["{"]
            items = list(obj.items())
            for i, (k, v) in enumerate(items):
                comma = "," if i < len(items) - 1 else ""
                lines.append(f'{next_indent}"{k}": {_dump(v, indent_level + 2)}{comma}')
            lines.append(indent + "}")
            return "\n".join(lines)

        elif isinstance(obj, list):
            if is_basic_array(obj):
                return json.dumps(obj)
            else:
                lines = ["["]
                for i, item in enumerate(obj):
                    comma = "," if i < len(obj) - 1 else ""
                    lines.append(f"{next_indent}{_dump(item, indent_level + 2)}{comma}")
                lines.append(indent + "]")
                return "\n".join(lines)

        else:
            return json.dumps(obj)

    with open(filename, 'w', encoding='utf-8') as f:
        f.write(_dump(data, 0))
        f.write("\n")
        
def save_config_if_not_dry_run(original: Dict[str, Any], migrated: Dict[str, Any], path: str, dry_run: bool):
    if dry_run:
        original_str = json.dumps(original, indent=4).splitlines()
        migrated_str = json.dumps(migrated, indent=4).splitlines()
        diff = difflib.unified_diff(original_str, migrated_str, fromfile='original', tofile='migrated')
        print("\n".join(diff))
    else:
        custom_dump(migrated, path)
        print(f"✅ Saved migrated config to {path}")

def _apply_migration_chain(root_dir: str, config_data: Dict[str, Any], architecture: str, entity_type: str) -> Dict[str, Any]:
    current_version = config_data.get('version', '1.0.0')
    config_data['version'] = current_version
    
    latest_version = MigrationEngine.get_latest_version(root_dir, architecture, entity_type)
    if current_version == latest_version:
        return config_data
    migration_chain = MigrationEngine.get_migration_path(
        current_version=current_version,
        latest_version=latest_version,
        root_dir=root_dir,
        architecture=architecture,
        entity_type=entity_type
    )
    new_config_data = config_data
    for rule_file in migration_chain:
        print(f"🔧 Applying migration rule: {rule_file}")
        new_config_data = MigrationEngine.apply_migration_rules(new_config_data, rule_file)
    return new_config_data

def port_file_and_dependencies(root_dir: str, file_path: str, output_dir: str, base_source_dir: str, dry_run: bool, linux_root: str, source_root: str) -> Optional[str]:
    if file_path in PROCESSED_FILES:
        return PROCESSED_FILES[file_path]
    try:
        with open(file_path, 'r') as f:
            config_data: Dict[str, Any] = json.load(f)
        architecture = get_architecture(config_data)
        entity_type = normalize_entity_type(file_path)
        relative_path = os.path.relpath(file_path, base_source_dir)
        new_file_path = os.path.join(output_dir, relative_path)
        os.makedirs(os.path.dirname(new_file_path), exist_ok=True)
        source_dir = os.path.dirname(file_path)
        referenced_files = MigrationEngine.get_referenced_files(
            config_data, 
            entity_type, 
            source_dir, 
            source_root,  # Local path where source files are found
            linux_root    # Linux path prefix from CLI
        )
        for dep_type, dep_path in referenced_files:
            new_dep_path = port_file_and_dependencies(root_dir, dep_path, output_dir, base_source_dir, dry_run, linux_root, source_root)
            if new_dep_path:
                new_relative_path = os.path.relpath(new_dep_path, os.path.dirname(new_file_path))
                update_references(config_data, os.path.relpath(dep_path, source_dir), new_relative_path)
        ported_data = _apply_migration_chain(root_dir, config_data, architecture, entity_type)
        schema_path = get_schema_path(root_dir, architecture, entity_type, file_path)
        validate_config(ported_data, schema_path)
        save_config_if_not_dry_run(config_data, ported_data, new_file_path, dry_run)
        PROCESSED_FILES[file_path] = new_file_path
        return new_file_path
    except Exception as e:
        print(f"❌ FATAL ERROR porting {file_path}: {e}")
        return None

def main_external_porting(root_dir: str, input_file_path: str, output_dir: str, dry_run: bool, linux_root: str, source_root: str):
    PROCESSED_FILES.clear()
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)
    base_source_dir = os.path.dirname(os.path.dirname(input_file_path))
    print("--- Starting External Configuration Porting (Hierarchical) ---")
    print(f"Porting all dependencies starting from: {input_file_path}")
    print(f"Saving ported files to: {output_dir}")
    final_output_path = port_file_and_dependencies(
        root_dir=root_dir,
        file_path=os.path.abspath(input_file_path),
        output_dir=os.path.abspath(output_dir),
        base_source_dir=os.path.abspath(base_source_dir),
        dry_run=dry_run,
        linux_root=linux_root,
        source_root=source_root
    )
    if final_output_path:
        print(f"\n--- Porting Complete. Final Configuration saved to: {final_output_path} ---")
    else:
        print("\n--- Porting Failed. Check logs for errors. ---")

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Port an old configuration file and all its dependencies to the latest version.")
    parser.add_argument("--root_dir", required=True, help="The root directory containing validation and migration_rules folders (your git repo root).")
    parser.add_argument("--input_file", required=True, help="Path to the root JSON configuration file to start the porting from.")
    parser.add_argument("--output_dir", default="./ported_configs", help="Directory where the ported configuration tree will be saved.")
    parser.add_argument("--linux_root", required=True, help="Root path prefix used in config files (e.g., /etc/imaging)")
    parser.add_argument("--source_root", required=True, help="Actual local path where config files are stored")
    parser.add_argument("--dry_run", action="store_true", help="Preview changes without writing files.")
    args = parser.parse_args()

    main_external_porting(args.root_dir, args.input_file, args.output_dir, args.dry_run, args.linux_root, args.source_root)