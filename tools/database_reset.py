import os
import json
import hashlib
import argparse
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from migration_engine import MigrationEngine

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
        
def process_json_file(file_path: Path, root_path: Path):
    """
    Processes a single JSON file to set/overwrite version and metadata fields.
    This function will always write to the file, ensuring all files are aligned.

    Args:
        file_path: The Path object for the JSON file to process.
        root_path: The root directory of the database ('cfg').
    """
    print(f"Processing: {file_path}")
    try:
        # --- Step 1: Read the original content ---
        original_content = file_path.read_bytes()
        json_data = json.loads(original_content.decode('utf-8'))

        # --- Step 2+3: Prepare data for hashing by removing old metadata/version ---
        # Create a deep copy to avoid modifying the dictionary while iterating
        data_for_hashing = deepcopy(json_data)
        # --- Step 3: Calculate hash from the 'pure' content ---
        # Use a canonical JSON representation (sorted keys, no extra whitespace)
        # for a consistent hash result.
        content_hash = MigrationEngine._generate_content_hash(data_for_hashing)

        # --- Step 4: Overwrite the version field in the original data ---
        json_data['version'] = '1.0.0'

        # --- Step 5: Overwrite the metadata structure in the original data ---
        # Get the relative path to extract the architecture
        relative_path = file_path.relative_to(root_path)
        architecture = relative_path.parts[0] if relative_path.parts else "unknown"

        json_data['metadata'] = {
            'architecture': architecture,
            'description': '',
            'content_hash': content_hash,
            'generation_timestamp': datetime.now(timezone.utc).isoformat()
        }

        # --- Step 6: Write the updated content back to the file ---
        custom_dump(json_data, file_path)

    except json.JSONDecodeError:
        print(f"Error: Invalid JSON in file: {file_path}")
    except Exception as e:
        print(f"An unexpected error occurred with file {file_path}: {e}")

def migrate_database(root_folder: str):
    """
    Recursively finds all .json files in the given root folder and processes them.

    Args:
        root_folder: The path to the root configuration directory (e.g., 'cfg').
    """
    root_path = Path(root_folder)
    if not root_path.is_dir():
        print(f"Error: Root folder '{root_folder}' not found.")
        return

    print(f"Starting database migration in '{root_path.resolve()}'...")
    print("WARNING: This will overwrite any existing 'version' and 'metadata' fields.")

    for dirpath, _, filenames in os.walk(root_path):
        for filename in filenames:
            if filename.endswith('.json'):
                file_path = Path(dirpath) / filename
                process_json_file(file_path, root_path)

    print("\nMigration complete.")

if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description="""
        Runs a baseline migration script over a directory of JSON configurations.
        It forcefully sets 'version' to '1.0.0' and adds/overwrites a 'metadata'
        object in every JSON file. This is a destructive operation intended
        to align the entire database to a consistent starting point.
        """
    )
    parser.add_argument(
        'root_folder',
        type=str,
        help="The root folder of the configuration database (e.g., './cfg')."
    )

    args = parser.parse_args()
    migrate_database(args.root_folder)