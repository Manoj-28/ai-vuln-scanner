import json
import os
import sys
import re
import boto3
from botocore.exceptions import ClientError
from concurrent.futures import ThreadPoolExecutor, as_completed

CONFIG = {
    'sonar_report_path': '.husky/tmp/sonar-all-issues.json',
    'ignore_rule_path': '.husky/scripts/ignore-rule.json',
    'project_root': './',
    'aws_region': 'us-west-2',
#     'model_id': 'qwen.qwen3-coder-30b-a3b-v1:0',
    'model_id': 'deepseek.v3-v1:0',

    'dry_run': False,
    'max_workers': 5,
}

try:
    bedrock_client = boto3.client(
        service_name='bedrock-runtime',
        region_name=CONFIG['aws_region']
    )
except Exception as e:
    print(f"Error creating Bedrock client: {e}")
    sys.exit(1)


def read_ignore_rules(ignore_file_path):
    """
    Read and parse ignore rules JSON file.
    Returns a set of rule keys to ignore.
    """
    try:
        with open(ignore_file_path, 'r', encoding='utf-8') as f:
            ignore_data = json.load(f)
            return {rule['key'] for rule in ignore_data.get('unsafe_rules', [])}
    except FileNotFoundError:
        print(f"Warning: Ignore rule file not found at '{ignore_file_path}'. Continuing without ignoring rules.")
        return set()
    except (json.JSONDecodeError, KeyError) as e:
        print(f"Warning: Could not parse or find keys in '{ignore_file_path}': {e}. Continuing without ignoring rules.")
        return set()


def read_sonar_report(report_path):
    """
    Read and parse SonarQube JSON report.
    Returns the report as a dictionary.
    """
    try:
        with open(report_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        print(f"Error: SonarQube report not found at '{report_path}'")
        sys.exit(1)
    except json.JSONDecodeError:
        print(f"Error: Could not parse JSON from '{report_path}'")
        sys.exit(1)
    except Exception as e:
        print(f"Error reading SonarQube report: {e}")
        sys.exit(1)


def group_issues_by_file(issues):
    """
    Group issues by file path.
    Returns a dictionary mapping file paths to lists of issues.
    """
    file_issues_map = {}
    for issue in issues:
        try:
            file_path = issue['component'].split(':', 1)[1]
            if file_path not in file_issues_map:
                file_issues_map[file_path] = []

            file_issues_map[file_path].append({
                'key': issue.get('key'),
                'rule': issue.get('rule'),
                'severity': issue.get('severity'),
                'line': issue.get('line'),
                'message': issue.get('message'),
                'type': issue.get('type'),
                'effort': issue.get('effort'),
                'textRange': issue.get('textRange'),
            })
        except (KeyError, IndexError):
            print(f"Warning: Could not process issue component: {issue.get('component', 'N/A')}")

    return file_issues_map


def read_file_content(file_path):
    """
    Read file content.
    Returns the file content as a string.
    """
    try:
        full_path = os.path.join(CONFIG['project_root'], file_path)
        with open(full_path, 'r', encoding='utf-8') as f:
            return f.read()
    except FileNotFoundError:
        print(f"Error reading file {file_path}: File not found.", file=sys.stderr)
        return None
    except Exception as e:
        print(f"Error reading file {file_path}: {e}", file=sys.stderr)
        return None


def format_issues_for_prompt(issues):
    """
    Format issues for LLM prompt.
    Returns a formatted string of issues.
    """
    formatted_issues = []
    for i, issue in enumerate(issues, 1):
        formatted_issues.append(
            f"{i}. [{issue.get('severity')}] Line {issue.get('line')}: {issue.get('message')}\n"
            f"   Rule: {issue.get('rule')}\n"
            f"   Type: {issue.get('type')}\n"
            f"   Effort: {issue.get('effort')}"
        )
    return "\n\n".join(formatted_issues)

def load_prompt_template(template_file_path):
    """
    Loads the prompt template string from a file.
    Raises an error if the file is not found.
    """
    if not os.path.exists(template_file_path):
        raise FileNotFoundError(f"Prompt template file not found: {template_file_path}")
    
    with open(template_file_path, 'r', encoding='utf-8') as f:
        return f.read()


def generate_prompt(file_path, file_content, issues):
    """
    Generate prompt for LLM.
    """
    template_file = ".husky/scripts/prompt_template.txt" 
    
    try:
        prompt_template = load_prompt_template(template_file)
    except FileNotFoundError as e:
        print(f"ERROR: {e}")
        return "Failed to load prompt template." 
    
    issues_text = format_issues_for_prompt(issues)
    
    return f"""You are an expert code reviewer and developer. I have a file with SonarQube issues that need to be fixed.

FILE PATH: {file_path}

SONARQUBE ISSUES DETECTED:
{issues_text}

CURRENT FILE CONTENT:
```
{file_content}
```""" + prompt_template


def get_fixed_code_from_llm(file_path, file_content, issues):
    """
    Call AWS Bedrock LLM to fix code.
    Returns the fixed code as a string.
    """
    prompt = generate_prompt(file_path, file_content, issues)

    body = json.dumps({
        "messages": [
            {
                "role": "user",
                "content": prompt
            }
        ],
        "max_tokens": 4096,
        "temperature": 0.3,
    })

    try:
        response = bedrock_client.invoke_model(
            body=body,
            modelId=CONFIG['model_id'],
            accept="application/json",
            contentType="application/json"
        )
        response_body = json.loads(response.get('body').read())

        if response_body.get('choices') and response_body['choices'][0].get('message'):
            fixed_code = response_body['choices'][0]['message']['content']
            # Remove markdown code blocks if present
            fixed_code = re.sub(r'^```[\w]*\n', '', fixed_code, flags=re.MULTILINE)
            fixed_code = re.sub(r'\n```$', '', fixed_code, flags=re.MULTILINE)
            return fixed_code.strip()

        raise ValueError('No response content from LLM')
    except (ClientError, ValueError, KeyError) as e:
        print(f"Error calling LLM: {e}", file=sys.stderr)
        return None


def write_fixed_file(file_path, content):
    """
    Write fixed content to file.
    Returns True if successful, False otherwise.
    """
    try:
        full_path = os.path.join(CONFIG['project_root'], file_path)

        if CONFIG['dry_run']:
            print(f"[DRY RUN] Would write to: {full_path}")
            print('--- FIXED CONTENT PREVIEW ---')
            print(content[:500] + '...\n')
            return True

        with open(full_path, 'w', encoding='utf-8') as f:
            f.write(content)
        print(f"Successfully patched: {file_path}")
        return True
    except IOError as e:
        print(f"Error patching file {file_path}: {e}", file=sys.stderr)
        return False


def process_file(file_path, issues):
    """Process a single file."""

    # Read original file content
    file_content = read_file_content(file_path)
    if not file_content:
        print(f"Skipping {file_path} - could not read file")
        return {'success': False, 'file_path': file_path}

    # Get fixed code from LLM
    fixed_code = get_fixed_code_from_llm(file_path, file_content, issues)
    if not fixed_code:
        print(f"Skipping {file_path} - no fix received from LLM")
        return {'success': False, 'file_path': file_path}

    # Update original file with fixed code
    write_success = write_fixed_file(file_path, fixed_code)

    return {
        'success': write_success,
        'file_path': file_path,
        'issues_count': len(issues)
    }


def save_filtered_issues(filtered_issues, filename="filtered_issues.json"):
    with open(filename, "w") as f:
        json.dump(filtered_issues, f, indent=2)


def main():
    print(f"Reading report from: {CONFIG['sonar_report_path']}")
    print(f"Project root: {CONFIG['project_root']}")
    print(f"Using model: {CONFIG['model_id']}")
    print(f"concurrently using {CONFIG['max_workers']} workers.")
    mode = 'DRY RUN MODE - No files will be modified' if CONFIG['dry_run'] else 'LIVE MODE - Files will be modified'
    print(f"{mode}\n")

    ignore_rules = read_ignore_rules(CONFIG['ignore_rule_path'])
    if ignore_rules:
        print(f"Loaded {len(ignore_rules)} rules to ignore from '{CONFIG['ignore_rule_path']}'\n")

    report = read_sonar_report(CONFIG['sonar_report_path'])

    # Filter out ignored issues
    all_issues = report.get('issues', [])
    filtered_issues = [
        issue for issue in all_issues
        if issue.get('rule') not in ignore_rules and issue.get('status') == "OPEN"
    ]

    # save_filtered_issues(filtered_issues)

    issues_ignored_count = len(all_issues) - len(filtered_issues)
    if issues_ignored_count > 0:
        print(f"Ignored {issues_ignored_count} issues based on the ignore rule file.\n")

    print(f"Found {len(filtered_issues)} total issues in the report\n")

    # Group issues by file
    file_issues_map = group_issues_by_file(filtered_issues)
    print(f"Issues grouped into {len(file_issues_map)} files to be processed\n")

    results = []
    total_files = len(file_issues_map)

    with ThreadPoolExecutor(max_workers=CONFIG['max_workers']) as executor:
        future_to_file = {executor.submit(process_file, fp, iss): fp for fp, iss in file_issues_map.items()}

        processed_count = 0
        for future in as_completed(future_to_file):
            processed_count += 1
            file_path = future_to_file[future]
            try:
                result = future.result()
                results.append(result)
            except Exception as exc:
                print(f"{file_path} generated an exception: {exc}")
                results.append({'success': False, 'file_path': file_path, 'issues_count': 0})


    # Summary
    print('\n' + '=' * 80)
    print('SUMMARY')
    print('=' * 80)

    successful = sum(1 for r in results if r.get('success'))
    failed = sum(1 for r in results if not r.get('success'))
    total_issues_addressed = sum(r.get('issues_count', 0) for r in results if r.get('success'))

    print(f"Successfully processed: {successful} files")
    print(f"Failed: {failed} files")
    print(f"Total issues addressed: {total_issues_addressed}")

    if failed > 0:
        print('\nFailed files:')
        for r in results:
            if not r.get('success'):
                print(f"   - {r.get('file_path')}")

    print('\nLLM Code Fixing Completed')


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f'Fatal error: {e}', file=sys.stderr)
        sys.exit(1)
