import argparse
import json
import os
from collections import OrderedDict

# --- Core Logic: Modified and Extracted Function ---

def convert_3a_config_to_iqsettings(json_path, hdr_enabled: bool) -> OrderedDict:
    """
    Converts a 3A configuration JSON file into an OrderedDict suitable for 
    the "automatic_algorithms" section of an IQ settings file.
    
    The 'tables' processing is specialized to filter based on an 'hdr_enabled' flag.

    Args:
        json_path: Path to the 3A configuration JSON file.
        hdr_enabled: Boolean flag (True for "hdr_on", False for "hdr_off").
        
    Returns:
        An OrderedDict containing the structured data, or an empty OrderedDict on failure.
    """
    
    # Define the specialized load function inside the core logic
    def load_json_ordered(filepath):
        with open(filepath, 'r', encoding='utf-8') as f:
            # Use OrderedDict to preserve key order, which is often important in config files
            return json.load(f, object_pairs_hook=OrderedDict)

    # Determine the specific flag value based on the boolean input
    flag_key = "hdr"
    flag_value = hdr_enabled
    
    first_data = load_json_ordered(json_path)
    result = OrderedDict()

    # Basic structure validation
    if "root" not in first_data or not isinstance(first_data.get("root"), list):
        print(f"Error: JSON file '{json_path}' is missing a 'root' list.")
        return result

    for entry in first_data["root"]:
        if "classname" not in entry:
            continue

        classname = entry["classname"]
        # Create a new dictionary from the entry, excluding "classname"
        structured = OrderedDict((k, v) for k, v in entry.items() if k != "classname")

        # Handle the "tables" logic for filtering
        if "tables" in structured and isinstance(structured["tables"], list):
            selected = None
            for table in structured["tables"]:
                # Use the specific flag_key and flag_value derived from hdr_enabled
                if flag_key in table and table[flag_key] == flag_value:
                    # Select table content, excluding the filter key itself
                    selected = OrderedDict((k, v) for k, v in table.items() if k != flag_key)
                    break
            
            if selected:
                # Merge the selected table data into the structured dict
                structured.update(selected)
            
            # Remove the now-processed "tables" key
            del structured["tables"]

        # Only add if classname hasn't been seen before (first match wins)
        if classname not in result:
            result[classname] = structured

    return result
    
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
        
# -------------------------------------------------------------------------
def main():
    """
    Handles command-line arguments, file validation, core conversion, 
    and output file writing.
    """
    parser = argparse.ArgumentParser(
        description="Convert a 3A configuration JSON to a specific IQ settings format, "
                    "filtering based on HDR mode."
    )
    
    parser.add_argument(
        "config_path", 
        type=str, 
        help="Path to the input 3A configuration JSON file."
    )
    parser.add_argument(
        "output_path", 
        type=str, 
        help="Path for the output IQ settings JSON file."
    )
    parser.add_argument(
        "hdr_enabled", 
        type=lambda x: x.lower() in ('true', '1', 't', 'y', 'yes', 'on'),
        help="Boolean flag: 'true' (HDR enabled, selects 'hdr_on' tables) or 'false' (HDR disabled, selects 'hdr_off' tables)."
    )

    args = parser.parse_args()

    # 1. Validate the 3a config file path
    if not os.path.isfile(args.config_path):
        print(f"Error: Input 3A configuration file not found at path: {args.config_path}")
        return

    # 2. Run the core conversion function
    print(f"Processing '{args.config_path}' with HDR set to: {args.hdr_enabled}...")
    try:
        converted_data = convert_3a_config_to_iqsettings(args.config_path, args.hdr_enabled)
    except Exception as e:
        print(f"An unexpected error occurred during conversion: {e}")
        return

    # If the conversion failed (e.g., 'root' was missing) and returned empty
    if not converted_data:
        print("Warning: Conversion resulted in an empty configuration. Check input file format.")
        # Proceed to write an empty structure, or exit here if preferred
        # return 

    # 3. Structure the final output JSON
    final_output = OrderedDict({
        "automatic_algorithms": converted_data
    })

    # 4. Write the results to the output file
    try:
        custom_dump(final_output, args.output_path)
        print(f"Success: IQ settings written to '{args.output_path}'")
    except IOError as e:
        print(f"Error: Failed to write to output file '{args.output_path}': {e}")
    except Exception as e:
        print(f"An unexpected error occurred while writing the output: {e}")


if __name__ == "__main__":
    main()