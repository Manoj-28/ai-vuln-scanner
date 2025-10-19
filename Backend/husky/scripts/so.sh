#!/bin/bash

PROJECT_KEY="ab-service"
TOKEN="${SONAR_TOKEN}"
HOST="${SONAR_HOST}"

echo "Fetching SonarQube reports for $PROJECT_KEY..."

mkdir -p .husky/tmp

curl -u $TOKEN: \
  "$HOST/api/issues/search?componentKeys=ab-service&ps=500" \
  -o .husky/tmp/sonar-all-issues.json

echo "Reports saved!"
echo "- .husky/tmp/sonar-all-issues.json (all issues)"
