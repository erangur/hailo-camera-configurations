#!/bin/bash

# Exit on error
set -e

# Function to display usage information
usage() {
    echo "Usage: $0 -t <change_type>"
    echo "Change types:"
    echo "  config     - Configuration changes"
    echo "  schema     - Schema changes"
    exit 1
}

# Function to validate change type
validate_change_type() {
    local change_type=$1
    case $change_type in
        config|schema)
            return 0
            ;;
        *)
            echo "Error: Invalid change type '$change_type'"
            usage
            exit 1
            ;;
    esac
}

generate_labels() {
    local change_type=$1
    local labels=()
    # Add common labels
    labels+=("automated-ticket")
    
    # Add change type specific labels
    case $change_type in
        config)
            labels+=("configuration-change")
            ;;
        schema)
            labels+=("schema-change" "profile-manager")
            ;;
    esac
    
    # Convert labels array to JSON array format
    local json_labels="["
    local first=true
    
    for label in "${labels[@]}"; do
        if [ "$first" = true ]; then
            first=false
        else
            json_labels+=","
        fi
        # Properly escape the label and wrap in quotes
        json_labels+="\"${label//\"/\\\"}\""
    done
    
    json_labels+="]"
    echo "$json_labels"
}


initialize_jira_variables() {
    local change_type=$1
    # Set Jira ticket prefix based on change type
    case $change_type in
        config)
            jira_project_key="MSW"
            assignee_usr_id="712020:e7965893-2e92-44d2-b8f4-88e52654ceda"
            componenet_id="11532"
            epic_id="${jira_project_key}-13006"
            labels=$(generate_labels "$change_type")
            ;;
        schema)
            jira_project_key="TT"
            labels=$(generate_labels "$change_type")
            assignee_usr_id="5ecba5f92490cf0c09c849f5"
            epic_id="${jira_project_key}-711"
            ;;
    esac
}

create_payload_file() {
    PIPELINE_URL="https://bitbucket.org/${BITBUCKET_WORKSPACE}/${BITBUCKET_REPO_SLUG}/pipelines/results/${BITBUCKET_BUILD_NUMBER}"
    cat <<EOF > payload.json
    {
    "fields": {
        "project": {"key": "$jira_project_key"},
        "summary": "Bitbucket Pipelines #$BITBUCKET_BUILD_NUMBER detected that $change_type was changed",
        "issuetype": {"name": "Task"},
        "labels": $labels,
        "assignee": {"id": "$assignee_usr_id"}$(if [ -n "$componenet_id" ]; then printf ",\n        \"components\": [{\"id\": \"%s\"}]" "$componenet_id"; fi),
        "parent": {"key": "$epic_id"},
        "description": {
        "type": "doc",
        "version": 1,
        "content": [
            {
            "type": "paragraph",
            "content": [
                {
                "type": "text",
                "text": "This ticket was created automatically because $change_type files were changed. Please review the changes and take necessary actions.\nDetails of the pipeline run can be found here: $PIPELINE_URL"
                }
            ]
            }
        ]
        }
    }
    }
EOF
}

send_jira_request() {
    echo "=== Jira payload ==="
    cat payload.json
    echo "=== end payload ==="
    
    curl -u "$JIRA_USER_EMAIL:$JIRA_API_TOKEN_NEW" \
    -H "Content-Type: application/json" \
    -X POST \
    -d @payload.json \
    "https://hailotech.atlassian.net/rest/api/3/issue"
}

# Parse command line arguments
while getopts "t:" opt; do
    case $opt in
        t)
            change_type=$OPTARG
            ;;
        *)
            usage
            ;;
    esac
done


validate_change_type "$change_type"
initialize_jira_variables "$change_type"
create_payload_file
send_jira_request