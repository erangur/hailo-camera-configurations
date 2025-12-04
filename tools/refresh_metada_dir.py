import os
import json
import argparse
from typing import Dict, Any, List, Tuple
from migration_engine import MigrationEngine # Assumed to be importable

def is_basic_array(arr):
    """
    Checks if an array contains only basic types (int, float, str, bool, None).
    (Copied from migrate_repo.py)
    """
    return all(isinstance(x, (int, float, str, bool, type(None))) for x in arr)

def custom_dump(data, filename):
    """
    Custom function to dump JSON data with hybrid sorting (version/metadata first, others sorted).
    (Copied and fixed from migrate_repo.py)
    """
    def _dump(obj, indent_level=0):
        indent = " " * indent_level
        next_indent = " " * (indent_level + 2)

        if isinstance(obj, dict):
            lines = ["{"]
            SPECIAL_KEYS_ORDER = ['version', 'metadata']
            
            special_items = []
            content_items = []
            
            # Separate and sort content keys
            for k, v in obj.items():
                if k in SPECIAL_KEYS_ORDER:
                    special_items.append((k, v))
                else:
                    content_items.append((k, v))
                    
            sorted_content_items = sorted(content_items)
            
            # Reconstruct the final list of items: version, metadata, then sorted content
            items_to_dump = []
            version_item = next(((k, v) for k, v in special_items if k == 'version'), None)
            metadata_item = next(((k, v) for k, v in special_items if k == 'metadata'), None)
            
            if version_item:
                items_to_dump.append(version_item)
            if metadata_item:
                items_to_dump.append(metadata_item)
            
            items_to_dump.extend(sorted_content_items)

            # Dump all items
            for i, (k, v) in enumerate(items_to_dump):
                comma = "," if i < len(items_to_dump) - 1 else ""
                lines.append(f'{next_indent}"{k}": {_dump(v, indent_level + 2)}{comma}')
            lines.append(indent + "}")
            return "\n".join(lines)

        elif isinstance(obj, list):
            if is_basic_array(obj):
                return json.dumps(obj, separators=(',', ':'))
            else:
                lines = ["["]
                for i, item in enumerate(obj):
                    comma = "," if i < len(obj) - 1 else ""
                    lines.append(f'{next_indent}{_dump(item, indent_level + 2)}{comma}')
                lines.append(indent + "]")
                return "\n".join(lines)

        elif isinstance(obj, str):
            return json.dumps(obj)
        elif isinstance(obj, (int, float, bool, type(None))):
            return str(obj).lower() if isinstance(obj, bool) else str(obj)
        else:
            return json.dumps(obj)

    try:
        with open(filename, 'w') as f:
            f.write(_dump(data) + '\n')
    except Exception as e:
        print(f"Error dumping data to {filename}: {e}")

def find_json_files(start_dir: str) -> List[str]:
    """Finds all JSON files recursively within the specified directory."""
    json_files = []
    for dirpath, _, filenames in os.walk(start_dir):
        for f in filenames:
            if f.endswith('.json'):
                json_files.append(os.path.join(dirpath, f))
    return json_files

def load_json_config(file_path: str) -> Dict[str, Any]:
    """Loads a JSON file."""
    with open(file_path, 'r') as f:
        return json.load(f)

def main_refresh(target_dir: str):
    print(f"Starting metadata refresh for directory: {target_dir}")
    
    if not os.path.isdir(target_dir):
        print(f"❌ Error: Target path is not a valid directory: {target_dir}")
        return

    files = find_json_files(target_dir)
    refreshed_count = 0
    skipped_count = 0
    not_tracked_count = 0 # New counter for skipped files without metadata
    error_count = 0

    for file_path in files:
        try:
            print(f"Processing: {file_path}...", end='\r')
            config_data = load_json_config(file_path)
            
            # --- NEW CHECK: Skip files without a valid 'metadata' field ---
            if not isinstance(config_data.get('metadata'), dict):
                not_tracked_count += 1
                print(f"➖ Skipped (No metadata): {file_path}")
                continue
            # -----------------------------------------------------------
            
            # The core functionality: refresh metadata and get write decision
            updated_data, needs_write = MigrationEngine._refresh_metadata(config_data)
            
            if needs_write:
                custom_dump(updated_data, file_path)
                refreshed_count += 1
                print(f"✅ Refreshed and updated file: {file_path}")
            else:
                skipped_count += 1
                
        except json.JSONDecodeError:
            error_count += 1
            print(f"❌ Error processing {file_path}: Invalid JSON format. Skipping.")
        except Exception as e:
            error_count += 1
            print(f"❌ Error processing {file_path}: {e}")

    # ----------------------------------------------------------
    ## Final Summary
    print(f"\n--- Metadata Refresh Complete ---")
    print(f"Total JSON files found: {len(files)}")
    print(f"✅ Files updated (content hash changed or metadata initialized): {refreshed_count}")
    print(f"➖ Files skipped (content stable): {skipped_count}")
    print(f"➖ Files skipped (no metadata field): {not_tracked_count}")
    
    if error_count > 0:
        print(f"🛑 Found {error_count} errors during run.")
    else:
        print("🎉 No errors encountered.")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Refresh metadata (content_hash/timestamp) for JSON files in a given directory.")
    parser.add_argument("target_dir", help="The folder path to scan for configuration files (e.g., './my_non_config_files').")
    args = parser.parse_args()
    
    main_refresh(args.target_dir)