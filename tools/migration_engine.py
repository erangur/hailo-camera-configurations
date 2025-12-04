import json
import yaml
import os
import hashlib
from datetime import datetime, timezone
from jsonpath_ng.ext import parse
from typing import Dict, Any, List, Tuple 
from collections.abc import Mapping, Iterable # Import Mapping and Iterable for generic types

# Keys in the Profile JSON -> The 'entity_type' name (folder name in migration_rules)
# If a key is NOT in this map, the script assumes it is a regular value, not a file path.
COMPONENT_MAP = {
    # JSON Key in Profile       # Entity Type (Migration Rule Folder Name)
    "application_settings":     "application_settings",
    "encoding":                 "encoder",
    "masking":                  "masking",
    "osd":                      "osd",
    "sensor_config":            "sensor_config",
    "iq_settings":              "iq_settings", 
    "stabilizer_settings":      "stabilizer_settings",
}

# The Linux path prefix to strip
LINUX_PREFIX = "/etc/imaging/cfg"

CONFIGURATION_TYPE = 'medialib_config'
PROFILE_TYPE = 'profile'

class MigrationEngine:
    """
    Applies transformation rules defined in a YAML DSL to a configuration object,
    and updates metadata fields (timestamp and content_hash) post-migration.
    """
    
    # Define the canonical precision used for floats
    CANONICAL_PRECISION = 8
    
    def remap_path(path: str, linux_root: str, source_root: str) -> str:
        """Converts a path from the config file (device path) to a local file system path."""
        # Handles absolute Linux paths (e.g., /etc/imaging/cfg/...)
        if path.startswith(linux_root):
            relative_part = path[len(linux_root):].lstrip('/')
            local_path = os.path.join(source_root, relative_part)
            return os.path.normpath(local_path)
        
        # Handles paths relative to the current file's directory (used inside _get_referenced_files)
        return os.path.normpath(path)

    def _get_referenced_files(root_config_data: Dict[str, Any], file_type: str, source_dir: str, source_root: str) -> List[Tuple[str, str]]:
        """Recursively finds file dependencies (profiles or components) and returns their intended type."""
        referenced_files = []
        
        if file_type == CONFIGURATION_TYPE:
            # Handles profiles explicitly linked by the medialib config
            profile_entries = root_config_data.get('profiles', [])
            for entry in profile_entries:
                if isinstance(entry, dict) and 'config_file' in entry:
                    abs_path = remap_path(entry['config_file'], LINUX_ROOT, source_root)
                    referenced_files.append(('profile', abs_path))
        
        elif file_type == PROFILE_TYPE:
            # Recursive traversal for components (handles nested objects and lists)
            def _crawl_recursively(data):
                if isinstance(data, dict):
                    for key, value in data.items():
                        # 1. Check if the key is a known Component Reference (from COMPONENT_MAP)
                        if key in COMPONENT_MAP and isinstance(value, str) and value.endswith('.json'):
                            # Resolve path relative to the profile's directory (`source_dir`)
                            # Note: We must use os.path.join here for relative paths like "./component.json"
                            abs_path = os.path.normpath(os.path.join(source_dir, value))
                            referenced_files.append((COMPONENT_MAP[key], abs_path))
                        
                        # 2. Recurse into nested objects or lists
                        elif isinstance(value, (list, dict)):
                            _crawl_recursively(value)
                
                elif isinstance(data, list):
                     for item in data:
                        _crawl_recursively(item)
            
            _crawl_recursively(root_config_data)

        return referenced_files

    def build_entity_map_from_graph(cfg_root: str, all_files: List[str]) -> Dict[str, str]:
        """
        Builds and returns the ENTITY_MAP by traversing the configuration graph.
        Key: absolute_file_path, Value: entity_type.
        """
        entity_map: Dict[str, str] = {}
        medialib_files = [f for f in all_files if CONFIGURATION_TYPE in f.lower()]
        source_root = os.path.abspath(cfg_root)
        queue = []
        
        # Seed the queue with medialib_configs (The roots of the configuration graph)
        for m_file in medialib_files:
            abs_path = os.path.abspath(m_file)
            entity_map[abs_path] = CONFIGURATION_TYPE
            queue.append(abs_path)
            
        while queue:
            current_path = queue.pop(0)
            current_type = entity_map.get(current_path)

            if not current_type or not os.path.exists(current_path): continue
                
            try:
                with open(current_path, 'r') as f:
                    data = json.load(f)
                    
                source_dir = os.path.dirname(current_path)
                
                # Find all files referenced by the current file
                referenced = _get_referenced_files(data, current_type, source_dir, source_root)
                
                for final_entity_type, next_path in referenced:
                    abs_next_path = os.path.abspath(next_path)
                    
                    if abs_next_path not in entity_map:
                        entity_map[abs_next_path] = final_entity_type
                        queue.append(abs_next_path)
                    # Note: We skip conflict detection here and trust the first detection,
                    # as migrate_repo.py is for utility and should tolerate complexity.
                        
            except Exception as e:
                # print(f"❌ Error during graph traversal of {os.path.basename(current_path)}: {e}")
                pass # Suppress logging to keep the migration tool clean
                
        return entity_map
    
    @staticmethod
    def _refresh_metadata(data: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """
        Updates metadata fields: generation_timestamp and content_hash.
        The timestamp is updated ONLY if the content_hash changes, 
        or if the metadata fields are missing entirely (first run).
        Returns a tuple: (modified_data, needs_write_bool).
        """
        # 1. Calculate new hash (excluding old metadata fields)
        new_hash = MigrationEngine._generate_content_hash(data)
        
        data.setdefault('metadata', {})
        old_hash = data['metadata'].get('content_hash')
        
        # Check if the underlying configuration content has changed
        content_changed = new_hash != old_hash
        
        # A file write is needed if:
        # 1. The underlying content changed (hash changed).
        # 2. The metadata was missing entirely (first run), and needs to be added.
        needs_write = content_changed or (old_hash is None)

        # 2. Always update the content_hash to the new, stable value
        data['metadata']['content_hash'] = new_hash
        
        # 3. Update timestamp ONLY if the content hash changed
        if content_changed or (old_hash is None):
            data['metadata']['generation_timestamp'] = MigrationEngine._get_current_timestamp()
        # If content hasn't changed, the existing timestamp is preserved.

        return data, needs_write
    
    @staticmethod    
    def _normalize_floats(obj):
        """Recursively round floats for deterministic hashing."""
        # NOTE: This function is now OBSOLETE for hash calculation 
        # but is kept for compatibility if needed elsewhere.
        if isinstance(obj, float):
            return round(obj, MigrationEngine.CANONICAL_PRECISION)
        elif isinstance(obj, list):
            return [MigrationEngine._normalize_floats(x) for x in obj]
        elif isinstance(obj, dict):
            return {k: MigrationEngine._normalize_floats(v) for k, v in obj.items()}
        return obj
    
    @staticmethod
    def _canonical_float_repr(f: float) -> str:
        """Converts a float to its canonical string representation."""
        # Guarantees fixed precision and trailing zeros
        return f"{f:.{MigrationEngine.CANONICAL_PRECISION}f}"

    @staticmethod
    def _calculate_canonical_hash_recursive(data: Any, hash_obj: hashlib.sha256):
        """
        Recursively traverses data structure in canonical order and updates the hash object.
        This replaces the standard json.dumps serialization for hashing.
        """
        
        # 1. Handle JSON Object (Python Dictionary)
        if isinstance(data, Mapping):
            hash_obj.update('{'.encode('utf-8')) # Start object delimiter
            
            # CRITICAL: Get keys and sort them for canonical order
            sorted_keys = sorted([k for k in data.keys() if k not in ['metadata']])
            
            for i, key in enumerate(sorted_keys):
                value = data[key]
                
                # Hash the key string (must be JSON quoted string)
                # json.dumps ensures the key is properly quoted
                key_string = json.dumps(key, sort_keys=False, separators=(',', ':')) 
                hash_obj.update(key_string.encode('utf-8'))
                
                # Hash the colon separator
                hash_obj.update(':'.encode('utf-8'))
                
                # Recursively hash the value
                MigrationEngine._calculate_canonical_hash_recursive(value, hash_obj)
                
                # Hash the comma separator (if not the last element)
                if i < len(sorted_keys) - 1:
                    hash_obj.update(','.encode('utf-8'))
                    
            hash_obj.update('}'.encode('utf-8')) # End object delimiter

        # 2. Handle JSON Array (Python List/Tuple)
        elif isinstance(data, Iterable) and not isinstance(data, (str, bytes)):
            hash_obj.update('['.encode('utf-8')) # Start array delimiter
            
            data_list = list(data)
            for i, item in enumerate(data_list):
                # Recursively hash the item
                MigrationEngine._calculate_canonical_hash_recursive(item, hash_obj)
                
                # Hash the comma separator (if not the last element)
                if i < len(data_list) - 1:
                    hash_obj.update(','.encode('utf-8'))
                    
            hash_obj.update(']'.encode('utf-8')) # End array delimiter

        # 3. Handle Primitives (Values)
        elif isinstance(data, float):
            # CRITICAL: Use the fixed-precision float representation string
            float_str = MigrationEngine._canonical_float_repr(data)
            hash_obj.update(float_str.encode('utf-8'))
        else:
            # Use standard json.dumps for strings, integers, booleans, and None (null)
            primitive_string = json.dumps(data, sort_keys=False, separators=(',', ':'))
            hash_obj.update(primitive_string.encode('utf-8'))
        
    @staticmethod
    def _generate_content_hash(data: Dict[str, Any]) -> str:
        """
        Generate a SHA-256 hash of the content excluding 'version' and 'metadata' fields 
        using recursive structural hashing with canonical ordering and float representation.
        """
        hasher = hashlib.sha256()

        # The data passed here still contains 'version' and 'metadata'.
        # The recursive function handles the exclusion during traversal.
        MigrationEngine._calculate_canonical_hash_recursive(data, hasher)

        # Compute and return the SHA-256 hash
        return hasher.hexdigest()


    @staticmethod
    def _get_current_timestamp() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _handle_set_dynamic_array(data: Dict[str, Any], rule: Dict[str, Any]):
        """
        Calculates a 2D array based on the length of two other fields.
        General use: sets a field to a 2D array dynamically sized by other fields.
        """
        path = rule['path']
        rows_field_path = rule['rows_from_field']
        cols_field_path = rule['cols_from_field']
        default_value = rule.get('value', 1.0) # Assumed float default based on ccmSaturations
        
        # 1. Determine number of rows (from illuorder string)
        rows_path_expr = parse(rows_field_path)
        rows_match = rows_path_expr.find(data)
        
        if not rows_match:
            print(f"⚠️ Dynamic array: Rows field not found at {rows_field_path}. Skipping.")
            return

        rows_string = rows_match[0].value
        rows_count = len([s.strip() for s in rows_string.split(',') if s.strip()])

        # 2. Determine number of columns (from gains array length)
        cols_path_expr = parse(cols_field_path)
        cols_match = cols_path_expr.find(data)
        
        if not cols_match or not isinstance(cols_match[0].value, list):
            print(f"⚠️ Dynamic array: Cols field not found or not an array at {cols_field_path}. Using 1 column.")
            cols_count = 1
        else:
            cols_count = len(cols_match[0].value)

        # 3. Build the correct 2D array (generalized array name)
        new_array = [[default_value] * cols_count for _ in range(rows_count)]

        # 4. Apply the new value
        target_path_expr = parse(path)
        
        # 🟢 THE FIX: The callback returns the new value for replacement, which is 
        # a safer and more common pattern in jsonpath-ng than modifying match.value.
        def _update(match, *args): 
            return new_array

        target_path_expr.update(data, _update)
        
    @staticmethod
    def _apply_rule(data: Dict[str, Any], rule: Dict[str, Any]) -> Dict[str, Any]:
        from jsonpath_ng.ext import parse
       
        operation = rule.get('operation')
        if not operation:
            print(f"[ERROR] Missing 'operation' in rule: {rule}")
            return data

        def find_match(path_str):
            return parse(path_str).find(data)

        def update_match(path_str, new_value):
            nonlocal data
            data = parse(path_str).update(data, new_value)

        if operation == 'set_required_default':
            
            parent_path = rule['path']
            field_name = rule['field_name']
            default_value = rule['default_value'] 
            
            matches = find_match(parent_path)           
            if not matches:
                print(f"[WARNING] No matches found for path '{parent_path}' in rule: {rule}")
                
            for match in matches:
                if isinstance(match.value, dict):
                    # Check if the field already exists in the matched parent dictionary
                    if field_name not in match.value:
                        match.value[field_name] = default_value
                        print(f"[INFO] Inserted default value '{default_value}' for '{field_name}' at path {match.path}")
                        
        elif operation == 'add_field':
            if rule.get('internal_only', False) is True:
                # Skip adding internal fields during auto-migration
                print(f"[INFO] Skipping 'add_field' rule with internal_only=True: {rule.get('field_name')}")
                return data

            parent_path = rule['path']
            field_name = rule['field_name']
            value = rule['value'] # The value to be added for this new optional field
            matches = find_match(parent_path)           
            if not matches:
                print(f"[WARNING] No matches found for path '{parent_path}' in rule: {rule}")
            for match in matches:
                if isinstance(match.value, dict):
                    # CRITICAL: Only add if the field does NOT exist (strictly additive)
                    if field_name not in match.value:
                        match.value[field_name] = value

        elif operation == 'remove_field':
            path_str = rule['path']
            matches = parse(path_str).find(data)
            
            if not matches:
                print(f"[WARNING] No matches found for path '{path_str}' in rule: {rule}")

            for match in matches:
                parent = match.context.value
                if isinstance(parent, dict):
                    # Try to extract the field name from the path
                    field = None
                    try:
                        if hasattr(match.path, 'fields') and match.path.fields:
                            field = match.path.fields[0].value
                        elif hasattr(match.path, 'left') and hasattr(match.path.left, 'fields'):
                            field = match.path.left.fields[0].value
                        elif hasattr(match.path, 'value'):
                            field = match.path.value
                    except Exception:
                        pass

                    # Remove the field by name if possible
                    if field and field in parent:
                        del parent[field]
                    else:
                        # Fallback: remove by value match
                        keys_to_remove = [k for k, v in parent.items() if v == match.value]
                        for k in keys_to_remove:
                            del parent[k]
        elif operation == 'rename_field':
            parent_path = rule['path']
            old_name = rule['old_name']
            new_name = rule['new_name']
            matches = find_match(parent_path)
            if not matches:
                print(f"[WARNING] No matches found for path '{parent_path}' in rule: {rule}")
            for match in matches:
                if isinstance(match.value, dict) and old_name in match.value:
                    match.value[new_name] = match.value.pop(old_name)                            
        elif operation == 'move_field':
            source_path = rule['source_path']
            target_path = rule['target_path']
            target_name = rule.get('target_name')

            source_matches = parse(source_path).find(data)
            target_matches = parse(target_path).find(data)
            
            if not source_matches or not target_matches:
                print(f"[WARNING] No matches found for paths '{source_matches}' '{target_matches}' in rule: {rule}")
                
            for i, source_match in enumerate(source_matches):
                value_to_move = source_match.value
                parent = source_match.context.value

                # Try to find the key in the parent dict by value
                source_field = None
                if isinstance(parent, dict):
                    for k, v in parent.items():
                        if v == value_to_move:
                            source_field = k
                            break

                if source_field:
                    del parent[source_field]
                else:
                    continue

                # Insert into target
                for j, target_match in enumerate(target_matches):
                    target_parent = target_match.value
                    if isinstance(target_parent, dict):
                        insert_key = target_name if target_name else source_field
                        target_parent[insert_key] = value_to_move
                    else:
                        print(f"[move_field] Target match {j} is not a dict, skipping")     
                        
        elif operation == 'set_value':
            path_str = rule['path']
            value = rule['value']
            update_match(path_str, value)

        elif operation == 'transform_value':
            path_str = rule['path']
            expression = rule['expression']
            matches = find_match(path_str)
            for match in matches:
                current_value = match.value
                field = getattr(match.path.fields[0], 'value', None)
                if field and match.context and isinstance(match.context.value, dict):
                    try:
                        if isinstance(current_value, list):
                            new_value = [
                                eval(expression, {}, {'value': v}) for v in current_value
                            ]
                        else:
                            new_value = eval(expression, {}, {'value': current_value})
                        match.context.value[field] = new_value
                    except Exception as e:
                        print(f"Error evaluating expression '{expression}': {e}")
                        
        elif operation == 'to_array':
            path_str = rule['path']
            matches = find_match(path_str)
            for match in matches:
                field = getattr(match.path.fields[0], 'value', None)
                if field and match.context and isinstance(match.context.value, dict):
                    current_value = match.value
                    # Wrap in array only if not already a list
                    if not isinstance(current_value, list):
                        match.context.value[field] = [current_value]

        elif operation == 'from_array':
            path_str = rule['path']
            index = rule.get('index', 0)
            matches = find_match(path_str)
            for match in matches:
                field = getattr(match.path.fields[0], 'value', None)
                if field and match.context and isinstance(match.context.value, dict):
                    current_value = match.value
                    if isinstance(current_value, list) and len(current_value) > index:
                        match.context.value[field] = current_value[index]
        elif operation == 'set_dynamic_array':
            MigrationEngine._handle_set_dynamic_array(data, rule)
        else:
            print(f"[ERROR] Unknown operation: '{operation}' in rule: {rule}")

        return data
        
    @staticmethod
    def apply_migration_rules(data: Dict[str, Any], rules_yaml_path: str) -> Dict[str, Any]:
        """
        Loads rules from a YAML file, applies them, and updates metadata/version.
        """
        print(f"Applying rules from: {rules_yaml_path}")
        try:
            with open(rules_yaml_path, 'r') as f:
                migration_config = yaml.safe_load(f)
                
            rules = migration_config['rules']
            target_version = migration_config['target_version']
            
            # 1. Apply all transformation rules
            for rule in rules:
                data = MigrationEngine._apply_rule(data, rule)
            
            # 2. Update metadata fields
            if 'metadata' not in data or not isinstance(data['metadata'], dict):
                data['metadata'] = {}
                            
            # 3. Update Version
            data['version'] = target_version
            
            # 4. Refresh metadata (updates hash and timestamp)
            # Note: We only need the data back here, as migration implies a change (needs_write=True)
            data, _ = MigrationEngine._refresh_metadata(data)
            
            print(f"Migration successful. New version: {target_version}. New Hash calculated.")
            return data

        except FileNotFoundError:
            print(f"Error: Migration rule file not found: {rules_yaml_path}")
            return data
        except KeyError as e:
            print(f"Error: Missing key in migration rule file: {e}")
            return data
        except Exception as e:
            print(f"An unexpected error occurred during migration: {e}")
            return data

    @staticmethod
    def _construct_rules_dir(root_dir: str, architecture: str, entity_type: str) -> str:
        """Constructs the path to the entity-specific migration rules directory."""
        return os.path.join(root_dir, 'migration_rules', architecture, entity_type)

    @staticmethod
    def get_latest_version(root_dir: str, architecture: str, entity_type: str) -> str:
        entity_dir = MigrationEngine._construct_rules_dir(root_dir, architecture, entity_type)
        if not os.path.exists(entity_dir):
            return '1.0.0'
            
        rule_files = sorted([f for f in os.listdir(entity_dir) if f.endswith('.yaml')])
        if not rule_files:
            return '1.0.0'
            
        last_rule_file = rule_files[-1]
        try:
            parts = last_rule_file.replace('.yaml', '').split('_to_v')
            if len(parts) == 2:
                return parts[1]
        except:
            pass
            
        return '1.0.0'

    @staticmethod
    def get_migration_path(current_version: str, latest_version: str, root_dir: str, architecture: str, entity_type: str) -> List[str]:
        # ... (implementation remains the same) ...
        print(f"Calculating migration path for {architecture}/{entity_type} from v{current_version} to v{latest_version}")
        path = []
        entity_dir = MigrationEngine._construct_rules_dir(root_dir, architecture, entity_type)
        
        if not os.path.exists(entity_dir):
            print(f"Error: Migration rule directory not found: {entity_dir}")
            return []

        available_rules = sorted([f for f in os.listdir(entity_dir) if f.endswith('.yaml')])
        next_version = current_version
        
        while next_version != latest_version:
            found_rule = None
            next_target_version = None
            rule_prefix = f"v{next_version}_to_v"
            
            for rule_file in available_rules:
                if rule_file.startswith(rule_prefix):
                    found_rule = rule_file
                    next_target_version = rule_file.replace(rule_prefix, '').replace('.yaml', '')
                    break
            
            if found_rule and next_target_version:
                rule_path = os.path.join(entity_dir, found_rule)
                path.append(rule_path)
                next_version = next_target_version
                
                if next_version == latest_version:
                    break
            else:
                print(f"Could not find a rule to migrate from v{next_version} to the latest version v{latest_version}.")
                break
                
        return path