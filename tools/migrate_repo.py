import os
import json
import argparse
import re
import yaml
from migration_engine import MigrationEngine
from typing import Dict, List, Any

ENTITY_MAP: Dict[str, str] = {}

def is_basic_array(arr):
    """
    Checks if an array contains only basic types (int, float, str, bool, None).
    """
    return all(isinstance(x, (int, float, str, bool, type(None))) for x in arr)

def custom_dump(data, filename):
    """
    Custom function to dump JSON data, keeping basic arrays on a single line
    for cleaner diffs, while properly indenting objects.
    """
    def _dump(obj, indent_level=0):
        indent = " " * indent_level
        next_indent = " " * (indent_level + 2)

        if isinstance(obj, dict):
            lines = ["{"]
            
            # 1. Define keys that require a fixed, non-alphabetical order
            SPECIAL_KEYS_ORDER = ['version', 'metadata']
            
            special_items = []
            content_items = []
            
            # 2. Separate special keys from content keys
            for k, v in obj.items():
                if k in SPECIAL_KEYS_ORDER:
                    special_items.append((k, v))
                else:
                    content_items.append((k, v))
                    
            # 3. Sort content items canonically
            sorted_content_items = sorted(content_items)
            
            # 4. Reconstruct the final list of items in the desired order
            items_to_dump = []
            
            # Ensure special items are placed in the predefined order (version then metadata)
            version_item = next(((k, v) for k, v in special_items if k == 'version'), None)
            metadata_item = next(((k, v) for k, v in special_items if k == 'metadata'), None)
            
            if version_item:
                items_to_dump.append(version_item)
            if metadata_item:
                items_to_dump.append(metadata_item)
            
            # Add the rest of the keys (content)
            items_to_dump.extend(sorted_content_items)

            # 5. Dump all items
            for i, (k, v) in enumerate(items_to_dump):
                comma = "," if i < len(items_to_dump) - 1 else ""
                # Recursively call _dump for values
                lines.append(f'{next_indent}"{k}": {_dump(v, indent_level + 2)}{comma}')
            lines.append(indent + "}")
            return "\n".join(lines)

        elif isinstance(obj, list):
            if is_basic_array(obj):
                # Use standard json.dumps for basic arrays to keep them on one line
                return json.dumps(obj, separators=(',', ':'))
            else:
                lines = ["["]
                for i, item in enumerate(obj):
                    comma = "," if i < len(obj) - 1 else ""
                    # Recursively call _dump for non-basic items
                    lines.append(f'{next_indent}{_dump(item, indent_level + 2)}{comma}')
                lines.append(indent + "]")
                return "\n".join(lines)

        elif isinstance(obj, str):
            # Handle strings (including embedded newlines if any)
            return json.dumps(obj)
        elif isinstance(obj, (int, float, bool, type(None))):
            # Handle primitives
            return str(obj).lower() if isinstance(obj, bool) else str(obj)
        else:
            # Fallback for anything unexpected
            return json.dumps(obj)

    try:
        with open(filename, 'w') as f:
            f.write(_dump(data) + '\n')
    except Exception as e:
        print(f"Error dumping data to {filename}: {e}")

def find_all_json_files(cfg_root: str) -> List[str]:
    all_files = []
    for dirpath, _, filenames in os.walk(cfg_root):
        for f in filenames:
            if f.endswith('.json'):
                all_files.append(os.path.join(dirpath, f))
    return all_files

def normalize_entity_type(file_path: str) -> str:
    """
    Determines the entity type by prioritizing the pre-built global ENTITY_MAP,
    then falling back to filename heuristics for files not found in the graph.
    """
    global ENTITY_MAP
    
    # 1. Robust Logic: Lookup in the pre-built map
    abs_path = os.path.abspath(file_path)
    entity = ENTITY_MAP.get(abs_path)
    if entity:
        return entity
    
    # 2. Fallback to Legacy Heuristics
    # This ensures files that are NOT referenced by a medialib config can still be processed.
    path_lower = file_path.lower()
    filename = os.path.basename(file_path)

    if 'medialib_configs' in path_lower:
        return 'medialib_config'

    elif filename.endswith('_profile.json'):
        return 'profile'

    base_name = os.path.splitext(filename)[0]
    base_name = re.sub(r'_sink\d+$', '', base_name)
    return base_name


def get_architecture(config_data: Dict[str, Any]) -> str:
    return config_data.get('metadata', {}).get('architecture', None)

def build_migration_graph(rule_dir: str) -> Dict[str, str]:
    graph = {}
    pattern = re.compile(r'v(\d+\.\d+\.\d+)_to_v(\d+\.\d+\.\d+)\.yaml')
    if not os.path.exists(rule_dir):
        return graph
        
    for f in os.listdir(rule_dir):
        match = pattern.match(f)
        if match:
            src, tgt = match.groups()
            graph[src] = tgt
    return graph

def validate_rules_yaml(rule_path: str, rule_errors: List[str]) -> bool:
    """
    Checks if a migration rule YAML file is syntactically valid and structurally complete.
    Errors are appended to the rule_errors list instead of being printed immediately.
    """
    if not os.path.exists(rule_path):
        return False
        
    try:
        with open(rule_path, 'r') as f:
            migration_config = yaml.safe_load(f)

        if not isinstance(migration_config, dict):
            rule_errors.append(f"❌ Validation Error: YAML is not a dictionary :: {rule_path}")
            return False
            
        if 'rules' not in migration_config:
            rule_errors.append(f"❌ Validation Error: Missing 'rules' key :: {rule_path}")
            return False
            
        if 'target_version' not in migration_config:
            rule_errors.append(f"❌ Validation Error: Missing 'target_version' key :: {rule_path}")
            return False
            
        return True
        
    except yaml.YAMLError as e:
        rule_errors.append(f"❌ YAML Syntax Error: Invalid YAML format :: {rule_path}\n   Details: {e}")
        return False
    except Exception as e:
        rule_errors.append(f"❌ General Rule Validation Error: {e} :: {rule_path}")
        return False

def diagnose_migration(cfg_root: str, rules_root: str) -> List[str]:
    files = find_all_json_files(cfg_root)
    print(f"Found {len(files)} JSON files under cfg/")
    
    issues: List[str] = []

    # --- Rule File Validation Check ---
    rule_validation_errors: List[str] = []
    
    for arch in os.listdir(rules_root):
        arch_path = os.path.join(rules_root, arch)
        if os.path.isdir(arch_path):
            for entity in os.listdir(arch_path):
                rule_dir = os.path.join(arch_path, entity)
                if os.path.isdir(rule_dir):
                    for rule_file in os.listdir(rule_dir):
                        if rule_file.endswith('.yaml'):
                            rule_path = os.path.join(rule_dir, rule_file)
                            # Pass the list to accumulate errors
                            validate_rules_yaml(rule_path, rule_validation_errors)

    if rule_validation_errors:
        issues.extend(rule_validation_errors)
        issues.append("🛑 ABORTING CONFIG DIAGNOSTICS: Fix rule validation errors above.")
        return issues
    # ----------------------------------

    for file_path in files:
        try:
            with open(file_path, 'r') as f:
                data = json.load(f)
            version = data.get('version')
            architecture = get_architecture(data)
            entity = normalize_entity_type(file_path)

            if not version:
                issues.append(f"❌ Missing version field :: {file_path}")
                continue
            if not architecture:
                issues.append(f"❌ Missing metadata.architecture :: {file_path}")
                continue

            rule_dir = os.path.join(rules_root, architecture, entity)
            if not os.path.exists(rule_dir):
                issues.append(f"❌ No migration rule directory: {rule_dir} :: {file_path}")
                continue

            graph = build_migration_graph(rule_dir)
            
            latest_version = MigrationEngine.get_latest_version(os.path.dirname(rules_root), architecture, entity)
            
            if version in graph:
                # Success message removed: don't print successful migrations in debug mode
                pass 
            else:
                if version == latest_version:
                    # Success message removed: don't print up-to-date files
                    pass 
                else:
                    issues.append(f"⚠️ No migration rule for version {version} towards {latest_version} :: {file_path}")

        except Exception as e:
            issues.append(f"❌ Error reading file: {file_path} :: {e}")
            
    return issues

def _success_print(message: str, force_print: bool):
    """Only prints if force_print is True (used for successful steps)."""
    if force_print:
        print(message)
        
def main_auto_migration(root_dir: str, debug: bool):
    cfg_root = os.path.join(root_dir, 'configurations_tree', 'cfg')
    rules_root = os.path.join(root_dir, 'migration_rules')

    if debug:
        # Debug mode now returns a list of issues
        print("--- Starting Auto-Migration Diagnostics ---")
        issues = diagnose_migration(cfg_root, rules_root)
        
        # Print summary of debug issues
        print(f"\n--- Diagnostic Summary (Found {len(issues)} issues) ---")
        if issues:
            for issue in issues:
                print(issue)
        else:
            print("✅ No migration rule or configuration file issues found.")
        print("----------------------------------------------------------")
        return

    print(f"--- Starting Auto-Migration (Suppressing Success Prints) ---")
    files = find_all_json_files(cfg_root)
    
    # New: List to collect all errors/warnings during migration
    migration_issues: List[str] = []
    
    migrated_count = 0
    refreshed_count = 0 

    for file_path in files:
        try:
            with open(file_path, 'r') as f:
                config_data = json.load(f)
            current_version = config_data.get('version')
            architecture = get_architecture(config_data)
            entity = normalize_entity_type(file_path)

            if not current_version:
                migration_issues.append(f"❌ Skipping file with missing version :: {file_path}")
                continue

            latest_version = MigrationEngine.get_latest_version(root_dir, architecture, entity)
            
            needs_write = False

            if current_version == latest_version:
                # Metadata Refresh for Up-to-Date Files
                config_data, needs_write = MigrationEngine._refresh_metadata(config_data)
                
                if needs_write:
                    refreshed_count += 1
                    # Use _success_print (force_print=False by default here)
                    # We only count it, not print it unless you enable force_print globally
            
            elif current_version < latest_version: 
                
                rule_dir = os.path.join(rules_root, architecture, entity)
                if not os.path.exists(rule_dir):
                    continue

                graph = build_migration_graph(rule_dir)
                
                if current_version in graph: 
                    # Set a flag to force print detailed steps for a file that is ACTUALLY migrating
                    is_migrating = True 
                    
                    while current_version in graph:
                        next_version = graph[current_version]
                        rule_file = f"v{current_version}_to_v{next_version}.yaml"
                        rule_path = os.path.join(rule_dir, rule_file)
                        
                        # Rule Validation Before Application
                        # Pass the list to accumulate rule errors
                        if not validate_rules_yaml(rule_path, migration_issues): 
                            migration_issues.append(f"❌ Stopping migration for {file_path}: Rule file {rule_file} is invalid. Fix the YAML error reported above.")
                            is_migrating = False # Stop printing migration steps if it fails
                            break 
                        
                        # Use the new success print function, but allow it to print when actual migration is happening
                        _success_print(f"🔄 Migrating {file_path} from v{current_version} to v{next_version}...", is_migrating)
                        
                        config_data = MigrationEngine.apply_migration_rules(config_data, rule_path)
                        current_version = config_data.get('version')
                        migrated_count += 1
                        needs_write = True
                else:
                    migration_issues.append(f"⚠️ Rule gap found for {architecture}/{entity}: cannot migrate from v{current_version} to v{latest_version}. Skipping {file_path}.")

            
            if needs_write:
                custom_dump(config_data, file_path)

        except Exception as e:
            migration_issues.append(f"❌ Error migrating/refreshing {file_path}: {e}")

    # --- Final Error Summary ---
    print(f"\n--- Migration Complete ---")
    
    if migration_issues:
        print(f"🛑 **Found {len(migration_issues)} Errors/Warnings during run. Details Below:**")
        for issue in migration_issues:
            print(issue)
        print("----------------------------------------------------------")
    else:
        print("✅ No errors or warnings encountered during migration.")

    print(f"Files fully migrated (schema/version updated): {migrated_count}")
    print(f"Files with metadata added or timestamp updated (content changed): {refreshed_count}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Auto-migrate config files to latest version.")
    parser.add_argument("root_dir", help="Root directory containing configurations_tree and migration_rules folders.")
    parser.add_argument("--debug", action="store_true", help="Run migration diagnostics instead of applying migrations.")
    args = parser.parse_args()
    main_auto_migration(args.root_dir, args.debug)