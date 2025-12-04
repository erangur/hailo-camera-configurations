import argparse
import os
import yaml
from packaging.version import Version, InvalidVersion
from collections import defaultdict

# Helper to find all migration files grouped by architecture/component
def find_migration_files(root_path):
    migration_map = defaultdict(list)
    for dirpath, _, filenames in os.walk(root_path):
        for file in filenames:
            if file.endswith(".yaml"):
                full_path = os.path.join(dirpath, file)
                try:
                    with open(full_path, 'r') as f:
                        data = yaml.safe_load(f)
                        if not data.get('consolidated', False):
                            key = os.path.relpath(dirpath, root_path)
                            migration_map[key].append(full_path)
                except Exception as e:
                    print(f"Skipping unreadable file {file}: {e}")
    return migration_map

# Consolidate migration files for a single component
def consolidate_migrations(file_list):
    migrations = []
    for file in file_list:
        with open(file, 'r') as f:
            try:
                data = yaml.safe_load(f)
                src_ver = Version(data['source_version'])
                tgt_ver = Version(data['target_version'])
                migrations.append((src_ver, tgt_ver, data, os.path.basename(file), os.path.dirname(file)))
            except (KeyError, InvalidVersion, yaml.YAMLError) as e:
                print(f"Skipping invalid file {file}: {e}")

    if not migrations:
        return

    # Sort by source_version
    migrations.sort(key=lambda x: x[0])

    # Consolidate
    source_version = str(migrations[0][0])
    target_version = str(migrations[-1][1])
    descriptions = []
    consolidated_rules = []

    for _, _, data, filename, _ in migrations:
        descriptions.append(f"From {filename}: {data.get('description', '')}")
        for rule in data.get('rules', []):
            rule['source_file'] = filename
            consolidated_rules.append(rule)

    consolidated_data = {
        "source_version": source_version,
        "target_version": target_version,
        "description": "Consolidated migration:
        " + "
        ".join(descriptions),
        "rules": consolidated_rules,
        "consolidated": True
    }

    # Write output to the same directory as the original files
    output_dir = migrations[0][4]
    output_file = os.path.join(output_dir, f"v{source_version}_to_v{target_version}.yaml")
    with open(output_file, 'w') as f:
        yaml.dump(consolidated_data, f, sort_keys=False)
    print(f"Created: {output_file}")

# Main execution
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Consolidate yaml migration rule files into a single migration rule",
        formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("user_input_path", type=Path, help="Path to the directory containing YAML migration rules files, can be a top level directory")
    migration_groups = find_migration_files(user_input_path)
    for _, files in migration_groups.items():
        consolidate_migrations(files)
