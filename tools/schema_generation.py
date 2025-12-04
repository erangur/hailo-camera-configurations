import os
import re
import json
import argparse
from pathlib import Path

# Regex patterns (unchanged)
RE_LITERAL_SCHEMA = re.compile(
    r'static\s+(?:const\s+)?nlohmann::json\s+([a-zA-Z0-9_]+)\s*=\s*R"\((.*?)\)"_json;',
    re.DOTALL
)
RE_COMPOUND_SCHEMA = re.compile(
    r'static\s+(?:const\s+)?nlohmann::json\s+([a-zA-Z0-9_]+)\s*=\s*\{\s*\{"(allOf|oneOf|anyOf)",\s*\{(.*?)\}\}\s*\};',
    re.DOTALL
)
RE_CONDITIONAL_SCHEMA = re.compile(
    r'static\s+nlohmann::json\s+([a-zA-Z0-9_]+)\s*=\s*is_env_variable_on\((.*?)\)\s*\?'
    r'\s*nlohmann::json::parse\((.*?)\)\s*:'
    r'\s*nlohmann::json::parse\((.*?)\);',
    re.DOTALL
)
RE_EXTERNAL_TEXT_SCHEMA = re.compile(
    r'static\s+constexpr\s+std::string_view\s+([a-zA-Z0-9_]+)\s*=\s*R"\((.*?)\)";',
    re.DOTALL
)


class SchemaParser:
    """Parses C++ header files to extract raw schema definitions."""
    def __init__(self):
        self.schemas = {}

    def parse_file(self, content, file_type):
        if file_type == 'secondary':
            for match in RE_EXTERNAL_TEXT_SCHEMA.finditer(content):
                name, schema_str = match.groups()
                self.schemas[name.strip()] = {'type': 'external_text', 'content': schema_str.strip()}
        elif file_type == 'primary':
            for match in RE_LITERAL_SCHEMA.finditer(content):
                name, schema_str = match.groups()
                self.schemas[name.strip()] = {'type': 'literal', 'content': schema_str.strip()}
            for match in RE_COMPOUND_SCHEMA.finditer(content):
                name, keyword, components_str = match.groups()
                components = [c.strip() for c in components_str.split(',') if c.strip()]
                self.schemas[name.strip()] = {'type': 'compound', 'keyword': keyword, 'components': components}
            for match in RE_CONDITIONAL_SCHEMA.finditer(content):
                name, env_var, true_schema, false_schema = match.groups()
                self.schemas[name.strip()] = {'type': 'conditional', 'env_var': env_var.strip(), 'true_schema': true_schema.strip(), 'false_schema': false_schema.strip()}


class SchemaResolver:
    """
    Resolves, composes, and correctly rewrites references ($ref) in schemas
    to be absolute and fully qualified based on a filename stem ID.
    """
    def __init__(self, all_schemas, internal_to_output_map, use_ranges):
        self.all_schemas = all_schemas
        self.internal_to_output_map = internal_to_output_map
        self.use_ranges = use_ranges
        self.resolution_cache = {}
        self.definition_map = self._build_definition_map()

    def _build_definition_map(self):
        """PASS 1: Scan all schemas to map every definition to its parent schema."""
        def_map = {}
        for internal_name, data in self.all_schemas.items():
            if data['type'] in ['literal', 'external_text']:
                try:
                    schema_content = json.loads(data['content'])
                    if 'definitions' in schema_content and isinstance(schema_content['definitions'], dict):
                        for def_name in schema_content['definitions']:
                            if def_name in def_map:
                                print(f"  [WARNING] Definition '{def_name}' is duplicated in both '{def_map[def_name]}' and '{internal_name}'. Using the latter.")
                            def_map[def_name] = internal_name
                except json.JSONDecodeError:
                    continue
        print(f"Built a global map of {len(def_map)} unique definitions.")
        return def_map
        
    def _harvest_and_merge_recursive(self, current_node: object, root_definitions: dict):
        """
        Recursively harvests 'definitions' from the schema and merges 'allOf' components with debug prints.
        """
        if not isinstance(current_node, dict):
            return

        # 1. HARVEST: Find and promote definitions found at this node
        if "definitions" in current_node and isinstance(current_node["definitions"], dict):
            defs_to_harvest = len(current_node["definitions"])
            print(f"[DEBUG HARVEST] Found definitions block at node (Title: {current_node.get('title', 'N/A')}). Harvesting {defs_to_harvest} definitions.")
            
            for def_name, def_content in current_node["definitions"].items():
                if def_name not in root_definitions:
                    root_definitions[def_name] = def_content
                    print(f"[DEBUG HARVEST] -> Merged new definition: {def_name}")
                else:
                    print(f"[DEBUG HARVEST] -> Skipping duplicate definition: {def_name}")
                    
            # CRITICAL: Remove the definitions block from the current node after harvesting
            del current_node["definitions"]
            print(f"[DEBUG HARVEST] Deleted 'definitions' key from current node.")
            
        # 2. MERGE COMPOSITION (allOf)
        if "allOf" in current_node and isinstance(current_node["allOf"], list):
            print(f"[DEBUG HARVEST] Found 'allOf' composition with {len(current_node['allOf'])} components. Merging...")
            all_of_list = current_node["allOf"]
            del current_node["allOf"]
            
            for component_schema in all_of_list:
                # Recursively process component before merging to ensure its definitions are harvested
                self._harvest_and_merge_recursive(component_schema, root_definitions)
                
                # Merge component content into current_node (the composite parent)
                for key, value in component_schema.items():
                    if key == "properties":
                        current_node.setdefault(key, {}).update(value)
                        print(f"[DEBUG HARVEST] -> Merged 'properties' from a component.")
                    elif key == "required":
                        current_required = current_node.setdefault(key, [])
                        new_required = [item for item in value if item not in current_required]
                        current_required.extend(new_required)
                        if new_required:
                            print(f"[DEBUG HARVEST] -> Merged {len(new_required)} new 'required' fields.")
                    elif key in ["allOf", "oneOf", "anyOf", "definitions"]:
                        continue
                    elif key not in current_node:
                        current_node[key] = value
                        print(f"[DEBUG HARVEST] -> Copied key '{key}' from component.")

        # 3. UNIVERSAL TRAVERSE: Recursively check all nested dictionary values and list items
        if isinstance(current_node, dict):
            for key, value in current_node.items():
                if key == "definitions": 
                    continue 
                
                if isinstance(value, (dict, list)):
                    self._harvest_and_merge_recursive(value, root_definitions)
        elif isinstance(current_node, list):
            for item in current_node:
                self._harvest_and_merge_recursive(item, root_definitions)
                
    def resolve(self, name):
        # ... [Initial debug prints and setup] ...
        
        final_schema = self._resolve_recursive(name) 
        root_definitions = final_schema.pop("definitions", {})
        
        # 1. Harvest and Merge Composition (allOf/definitions)
        self._harvest_and_merge_recursive(final_schema, root_definitions)
        
        # 2. Promote and Fix References Iteratively
        initial_def_count = 0
        iteration = 0
        while len(root_definitions) > initial_def_count:
            iteration += 1
            initial_def_count = len(root_definitions)
            print(f"[DEBUG RESOLVE] Starting Fix/Promote Iteration {iteration}. Initial Def Count: {initial_def_count}")
            
            # A. Traverse and fix references in the main schema body
            self._traverse_and_fix_refs_recursive(final_schema, root_definitions) 
            
            # B. CRITICAL: Also traverse and fix references within all collected definitions.
            # This ensures definitions like 'hailo_encoder' which use '$ref: "roi"' are fixed.
            for def_content in root_definitions.values():
                self._traverse_and_fix_refs_recursive(def_content, root_definitions)
            
            print(f"[DEBUG RESOLVE] End of Iteration {iteration}. New Def Count: {len(root_definitions)}")

        # CRITICAL FINAL STEP: Re-attach the collected definitions to the final schema
        if root_definitions:
            final_schema["definitions"] = root_definitions
            print(f"[DEBUG RESOLVE] Final definitions count for {name}: {len(root_definitions)}. Key kept and re-inserted.")
        else:
            print(f"[DEBUG RESOLVE] Definitions empty for {name}. No 'definitions' key inserted.")

        self.resolution_cache[name] = final_schema
        
        print(f"[{name}] Resolution complete. Final schema size (keys): {len(final_schema)}")
        print(f"{'='*80}\n")
        return final_schema

    def _resolve_recursive(self, name):
        """Recursively composes a schema by resolving its components."""
        if name not in self.all_schemas:
            raise ValueError(f"Schema '{name}' is referenced but not defined.")
        data = self.all_schemas[name]
        schema_type = data['type']

        if schema_type in ['literal', 'external_text']:
            try:
                return json.loads(data['content'])
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON in schema '{name}': {e}") from e
        elif schema_type == 'compound':
            keyword = data['keyword']
            resolved_components = [self._resolve_recursive(c) for c in data['components']]
            return {keyword: resolved_components}
        elif schema_type == 'conditional':
            schema_to_resolve = data['true_schema'] if self.use_ranges else data['false_schema']
            return self._resolve_recursive(schema_to_resolve)
        raise TypeError(f"Unknown schema type '{schema_type}' for schema '{name}'")

    def fix_references(self, final_schema: dict):
        """
        Public wrapper to run the reference fixing pass on the fully merged schema.
        """
        # Identify the definitions/components block of the fully merged schema
        definitions = final_schema.get('definitions', {})
        if not definitions:
            # Fallback for OpenAPI/Draft 2020+ if schemas are under components/schemas
            definitions = final_schema.get('components', {}).get('schemas', {})
        
        # Start the recursive traversal with the gathered definitions
        self._traverse_and_fix_refs_recursive(final_schema, definitions)

    def _traverse_and_fix_refs_recursive(self, current_node: object, root_definitions: dict):
        """
        Traverses the schema, resolves unqualified references, promotes their content 
        to root_definitions if missing, and then re-writes the reference string, with debug prints.
        """
        if isinstance(current_node, dict):
            # Handle the reference at the current node
            if "$ref" in current_node and isinstance(current_node["$ref"], str):
                ref_name = current_node["$ref"]
                
                # Check for unqualified reference: no fragment (#) and no URI scheme (:)
                if '#' not in ref_name and ':' not in ref_name:
                    print(f"[DEBUG REF FIX] Found unqualified reference: {ref_name}")
                    
                    # A. Promote Definition Content: If this reference is not yet in definitions, fetch it.
                    if ref_name not in root_definitions and ref_name in self.schemas:
                        print(f"[DEBUG REF FIX] -> Promoting content for schema: {ref_name}")
                        # Recursively resolve the full content of the referenced schema (recursive call to resolve)
                        def_content = self.resolve(ref_name) 
                        
                        if "$id" in def_content:
                            del def_content["$id"]
                            
                        root_definitions[ref_name] = def_content
                        print(f"[DEBUG REF FIX] -> Successfully promoted {ref_name}. Total definitions now: {len(root_definitions)}")
                    elif ref_name not in root_definitions:
                        print(f"[DEBUG REF FIX] -> WARNING: Unqualified reference '{ref_name}' not in root definitions and not a known schema. Skipping promotion/fix.")
                    
                    # B. Fix the reference string
                    if ref_name in root_definitions:
                        new_ref = f"#/definitions/{ref_name}"
                        current_node["$ref"] = new_ref
                        print(f"[DEBUG REF FIX] -> Fixed $ref: {ref_name} -> {new_ref}")
                # The reference is already qualified (e.g., #/definitions/...) or a URI (http://...)
                # We don't need to change anything but we can log for completeness
                elif ref_name.startswith("#/"):
                     # Skip the recursion on this ref value itself, but log it
                     print(f"[DEBUG REF FIX] Found qualified local reference: {ref_name}. Skipping fix.")
                
            # UNIVERSAL TRAVERSE: Recurse over all nested dictionary values
            for key, value in current_node.items():
                if key == "definitions": 
                    continue 
                self._traverse_and_fix_refs_recursive(value, root_definitions)
                
        elif isinstance(current_node, list):
            # UNIVERSAL TRAVERSE: Recurse over all items in the list
            for item in current_node:
                self._traverse_and_fix_refs_recursive(item, root_definitions)

def main():
    parser = argparse.ArgumentParser(
        description="Generate JSON schema files from C++ header files with corrected cross-references.",
        formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("primary_header", type=Path, help="Path to the primary C++ header file.")
    parser.add_argument("secondary_header", type=Path, help="Path to the secondary C++ header.")
    parser.add_argument("output_dir", type=Path, help="Directory to save the generated JSON files.")
    parser.add_argument("--roots-file", type=Path, required=True, help="Text file listing root schemas to generate and their output names.")
    parser.add_argument("--use-ranges", action='store_true', help="Simulate env var for conditional schemas.")
    args = parser.parse_args()

    for file_path in [args.primary_header, args.secondary_header, args.roots_file]:
        if not file_path.is_file():
            print(f"Error: Input file not found at '{file_path}'")
            return

    args.output_dir.mkdir(parents=True, exist_ok=True)
    print(f"Output directory is '{args.output_dir.resolve()}'")

    schema_parser = SchemaParser()
    schema_parser.parse_file(args.secondary_header.read_text(), 'secondary')
    schema_parser.parse_file(args.primary_header.read_text(), 'primary')
    print(f"Found a total of {len(schema_parser.schemas)} raw schema definitions.")

    internal_to_output_map = {name: None for name in schema_parser.schemas}
    schemas_to_generate = []
    
    print(f"Using explicit list of root schemas from '{args.roots_file.name}'")
    for line in args.roots_file.read_text().splitlines():
        clean_line = line.strip()
        if not clean_line or clean_line.startswith('#'): continue
        parts = [p.strip() for p in clean_line.split('=', 1)]
        internal_name, output_stem = (parts[0], parts[1]) if len(parts) > 1 else (parts[0], parts[0])
        if internal_name in schema_parser.schemas:
            internal_to_output_map[internal_name] = output_stem
            schemas_to_generate.append(internal_name)
        else:
            print(f"  [WARNING] Schema '{internal_name}' from roots file not found. Skipping.")

    print(f"\nInitializing resolver for {len(schemas_to_generate)} root schemas...")
    resolver = SchemaResolver(schema_parser.schemas, internal_to_output_map, args.use_ranges)
    
    for internal_name in schemas_to_generate:
        output_filename_stem = internal_to_output_map[internal_name]
        try:
            print(f"  -> Resolving '{internal_name}' -> '{output_filename_stem}.json'...")
            
            # 1. Resolve/Merge the schema structure
            final_schema = resolver.resolve(internal_name)
            
            # 2. CRITICAL FIX: Run the reference fixing pass on the merged schema
            resolver.fix_references(final_schema) 
            
            # 3. Set the canonical $id and write the file
            final_schema["$id"] = output_filename_stem

            output_path = args.output_dir / f"{output_filename_stem}.json"
            with open(output_path, 'w', encoding='utf-8') as f:
                json.dump(final_schema, f, indent=4)
                
        except (ValueError, TypeError) as e:
            print(f"    [ERROR] Could not generate schema for '{internal_name}': {e}")

    print("\nScript finished successfully.")


if __name__ == "__main__":
    main()