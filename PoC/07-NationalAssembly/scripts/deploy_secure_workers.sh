#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Run with sudo: sudo scripts/deploy_secure_workers.sh [all|summary|meeting|official|official-minutes|official-integration|executive|schedule|review|watch|notification|watch-summary|topic-report]" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Abort before stopping healthy services if the deployed DB cannot recover safely.
python3 "${SCRIPT_DIR}/check_runtime.py" --scope database
PROJECT_ENV="${PROJECT_DIR}/.env"
IMAGE="${POC07_IMAGE:-poc07-national-assembly-api:local}"
NETWORK="poc07-national-assembly"
TARGET="${1:-all}"

for required in "${PROJECT_ENV}"; do
  if [[ ! -f "${required}" ]]; then
    echo "Required environment file is missing: ${required}" >&2
    exit 1
  fi
done

umask 077
RUNTIME_DIR="$(mktemp -d /tmp/poc07-worker-env.XXXXXX)"
trap 'rm -rf -- "${RUNTIME_DIR}"' EXIT

make_env_file() {
  local output="$1"
  local allowlist="$2"
  awk -F= -v allowlist="${allowlist}" '
    BEGIN {
      count = split(allowlist, keys, ",")
      for (i = 1; i <= count; i++) allowed[keys[i]] = i
    }
    /^[[:space:]]*#/ || !index($0, "=") { next }
    $1 in allowed {
      value = substr($0, index($0, "=") + 1)
      if (value != "" || !($1 in selected)) selected[$1] = $0
    }
    END {
      for (i = 1; i <= count; i++) {
        key = keys[i]
        if (key in selected) print selected[key]
      }
    }
  ' "${PROJECT_ENV}" > "${output}"
  if [[ ",${allowlist}," == *",OPENROUTER_API_KEY,"* ]]; then
    sed -i 's|^OPENROUTER_API_KEY=.*$|OPENROUTER_API_KEY=gateway-local|' "${output}"
  fi
  chmod 600 "${output}"
}

deploy_worker() {
  local short_name="$1"
  local module="$2"
  local interval="$3"
  local allowlist="$4"
  local with_data_volume="$5"
  local requires_mistral="${6:-yes}"
  local extra_argument="${7:-}"
  local requires_openrouter="yes"
  local name="poc07-national-assembly-${short_name}-worker"
  local env_file="${RUNTIME_DIR}/${short_name}.env"
  local rollback="${name}-secret-scope-rollback-$(date -u +%Y%m%d%H%M%S)"

  make_env_file "${env_file}" "${allowlist},POC07_DB_POOL_SIZE"
  "${SCRIPT_DIR}/runtime_db_env.sh" "${short_name}" "${env_file}"
  if ! /usr/bin/grep -Eq '^DATABASE_URL=.+$' "${env_file}"; then
    echo "${short_name}: DATABASE_URL is not configured" >&2
    exit 1
  fi
  if [[ "${short_name}" == "executive-caption" ]]; then
    "${SCRIPT_DIR}/prepare_free_stt.sh" "${PROJECT_ENV}" "${env_file}" "${IMAGE}"
  fi
  if [[ "${short_name}" == "meeting-brief" ]] && ! grep -Eq '^MEETING_BRIEF_PROVIDER=mistral$' "${env_file}"; then
    sed -i '/^MISTRAL_API_KEY=/d' "${env_file}"
    requires_mistral=no
  fi
  if [[ "${requires_mistral}" == "yes" ]] && ! /usr/bin/grep -Eq '^MISTRAL_API_KEY=.+$' "${env_file}"; then
    echo "${short_name}: MISTRAL_API_KEY is not configured" >&2
    exit 1
  fi
  if [[ "${short_name}" == "meeting-brief" ]]; then
    if /usr/bin/grep -Eq '^MEETING_BRIEF_PROVIDER=(mistral|openai|auto)$' "${env_file}"; then
      requires_openrouter="no"
    fi
    if /usr/bin/grep -Eq '^MEETING_BRIEF_PROVIDER=(openai|auto)$' "${env_file}" \
      && ! /usr/bin/grep -Eq '^OPENAI_API_KEY=.+$' "${env_file}"; then
      echo "${short_name}: OPENAI_API_KEY is not configured" >&2
      exit 1
    fi
    if /usr/bin/grep -Eq '^MEETING_BRIEF_NVIDIA_ENABLED=(true|1)$' "${env_file}" \
      && ! /usr/bin/grep -Eq '^NVIDIA_API_KEY=.+$' "${env_file}"; then
      echo "${short_name}: NVIDIA_API_KEY is not configured" >&2
      exit 1
    fi
  fi

  python3 "${SCRIPT_DIR}/check_credit_env.py" "${name}" "${env_file}"
  if docker container inspect "${name}" >/dev/null 2>&1; then
    docker stop "${name}" >/dev/null
    docker rename "${name}" "${rollback}"
  else
    rollback=""
  fi

  local args=(
    docker run -d
    --name "${name}"
    --restart unless-stopped --log-opt max-size=20m --log-opt max-file=4
    --network "${NETWORK}"
    --env-file "${env_file}"
    -w /app
    -u appuser
  )
  if [[ "${with_data_volume}" == "yes" ]]; then
    args+=( -v "${PROJECT_DIR}/data:/app/data" )
  elif [[ "${short_name}" == "summary" || "${short_name}" == "meeting-brief" ]]; then
    mkdir -p "${PROJECT_DIR}/data/config"
    args+=( -v "${PROJECT_DIR}/data/config:/app/data/config:ro" )
  fi
  if [[ "${short_name}" == "official-minutes" ]]; then
    args+=( --memory 2g --memory-swap 2560m )
  fi
  args+=( "${IMAGE}" python -m "${module}" --interval "${interval}" )
  if [[ -n "${extra_argument}" ]]; then
    args+=( "${extra_argument}" )
  fi

  if ! "${args[@]}" >/dev/null; then
    docker rm -f "${name}" >/dev/null 2>&1 || true
    if [[ -n "${rollback}" ]]; then
      docker rename "${rollback}" "${name}"
      docker start "${name}" >/dev/null
    fi
    echo "${short_name}: deployment failed; previous container restored" >&2
    exit 1
  fi
  sleep 2
  local startup_error=""
  if [[ "$(docker inspect -f '{{.State.Running}}' "${name}" 2>/dev/null || true)" != "true" ]]; then
    startup_error="container is not running"
  elif [[ "${requires_openrouter}" == "yes" && ",${allowlist}," == *",OPENROUTER_BASE_URL,"* ]] && ! docker exec "${name}" python -c '
import os
import socket
from urllib.parse import urlparse

url = urlparse(os.environ["OPENROUTER_BASE_URL"])
with socket.create_connection((url.hostname, url.port or 80), timeout=5):
    pass
'; then
    startup_error="OpenRouter gateway is not reachable"
  fi
  if [[ -n "${startup_error}" ]]; then
    docker logs --tail 30 "${name}" >&2 || true
    docker rm -f "${name}" >/dev/null 2>&1 || true
    if [[ -n "${rollback}" ]]; then
      docker rename "${rollback}" "${name}"
      docker start "${name}" >/dev/null
    fi
    echo "${short_name}: startup failed (${startup_error}); previous container restored" >&2
    exit 1
  fi
  if [[ -n "${rollback}" ]]; then
    docker rm "${rollback}" >/dev/null
  fi
  echo "${short_name}: deployed with allowlisted environment"
}

GROUPED_MODELS="MODEL_WORKLOAD_GROUPS_ENABLED,OPENAI_MINI_MODEL,OPENAI_INTEGRATION_MODEL,OPENAI_ADVANCED_MODEL,OPENAI_MINI_DAILY_TOKEN_LIMIT,OPENAI_DAILY_TOKEN_LIMIT,OPENAI_CREDIT_GRANT_ID,OPENAI_CREDIT_EXPIRES_AT,OPENAI_CREDIT_BUDGET_USD,OPENAI_CREDIT_MONTH_START_RENEWAL,OPENAI_CREDIT_MONTH_END_RENEWAL,OPENAI_CREDIT_MONTHLY_BUDGET_USD,OPENAI_MONTHLY_CREDIT_FALLBACK_ENABLED,OPENAI_REALTIME_CREDIT_ENABLED,OPENAI_REALTIME_CREDIT_MODEL,OPENAI_REALTIME_CREDIT_MONTHLY_LIMIT_USD,OPENAI_REALTIME_CREDIT_PROTECTED_USD,OPENAI_OTHER_PROJECTS_MINI_TOKENS,OPENAI_OTHER_PROJECTS_MAIN_TOKENS,OPENAI_API_KEY,OPENAI_BASE_URL"
OPENROUTER_TEXT="${GROUPED_MODELS},DATABASE_URL,AI_ENRICHMENT_ENABLED,LLM_PROVIDER,LLM_MODEL,MEETING_BRIEF_MODEL,OPENROUTER_API_KEY,OPENROUTER_BASE_URL,OPENROUTER_DAILY_LIMIT,OPENROUTER_GATEWAY_STATUS_URL"
MEETING_BRIEF_TEXT="${OPENROUTER_TEXT},GROQ_AUX_ENABLED,GROQ_API_KEY,GROQ_AUX_MODEL,GROQ_AUX_DAILY_TOKENS,GROQ_AUX_DAILY_REQUESTS,GEMINI_AUX_ENABLED,GEMINI_API_KEY,GEMINI_AUX_MODEL,GEMINI_AUX_DAILY_TOKENS,GEMINI_AUX_DAILY_REQUESTS,MEETING_BRIEF_PROVIDER,MEETING_BRIEF_MISTRAL_MODEL,MEETING_BRIEF_OPENAI_MODEL,MEETING_BRIEF_NVIDIA_ENABLED,MEETING_BRIEF_NVIDIA_MODEL,MEETING_BRIEF_NVIDIA_MIN_INTERVAL_SECONDS,NVIDIA_API_KEY,NVIDIA_BASE_URL,OPENAI_API_KEY,OPENAI_BASE_URL,OPENAI_DAILY_TOKEN_LIMIT,OPENAI_INTEGRATION_RESERVED_TOKENS,MISTRAL_API_KEY,MISTRAL_BASE_URL,MISTRAL_MONTHLY_CREDIT_USD,MISTRAL_INPUT_USD_PER_MILLION,MISTRAL_OUTPUT_USD_PER_MILLION"
EXECUTIVE_AUDIO="DATABASE_URL,RAW_DATA_DIR"
WATCH_SUMMARY="DATABASE_URL,AI_ENRICHMENT_ENABLED,WATCH_LLM_ENABLED,WATCH_LLM_PROVIDER,WATCH_LLM_MODEL,OPENROUTER_API_KEY,OPENROUTER_BASE_URL,OPENROUTER_DAILY_LIMIT,WATCH_LLM_MONTHLY_BUDGET_USD,WATCH_LLM_DEBOUNCE_SECONDS,WATCH_LLM_MIN_NEW_MATCHES,WATCH_LLM_MAX_UPDATES_PER_SESSION"
WATCH_KAKAO="DATABASE_URL,WATCH_KAKAO_ENABLED,WATCH_KAKAO_REDIRECT_URI,WATCH_PUBLIC_BASE_URL,WATCH_KAKAO_REST_API_KEY,WATCH_KAKAO_CLIENT_SECRET,WATCH_KAKAO_TOKEN_ENCRYPTION_KEY"
TOPIC_REPORT="${GROUPED_MODELS},DATABASE_URL,TOPIC_REPORTS_ENABLED,TOPIC_REPORT_MODEL,TOPIC_REPORT_DAILY_LIMIT,TOPIC_REPORT_USER_DAILY_LIMIT,OPENROUTER_API_KEY,OPENROUTER_BASE_URL,OPENROUTER_DAILY_LIMIT,WATCH_LLM_MODEL,OFFICIAL_CHANGE_REPORTS_ENABLED,OFFICIAL_CHANGE_REPORT_MODEL,OFFICIAL_CHANGE_REPORT_DAILY_LIMIT"
SCHEDULE="DATABASE_URL,NATIONAL_ASSEMBLY_API_KEY,NATIONAL_ASSEMBLY_TIMEZONE,RAW_DATA_DIR,PROCESSED_DATA_DIR"

case "${TARGET}" in
  all)
    deploy_worker "summary" "app.ingestion.summary_worker" "2" "${OPENROUTER_TEXT}" "no" "no"
    deploy_worker "meeting-brief" "app.ingestion.meeting_brief_worker" "60" "${MEETING_BRIEF_TEXT}" "no" "yes"
    deploy_worker "official-minutes" "app.ingestion.official_minutes_worker" "300" "DATABASE_URL,NATIONAL_ASSEMBLY_API_KEY,RAW_DATA_DIR,PROCESSED_DATA_DIR" "yes" "no"
    deploy_worker "official-integration" "app.ingestion.official_integration_worker" "15" "${OPENROUTER_TEXT}" "no" "no"
    deploy_worker "executive-caption" "app.ingestion.executive_caption_worker" "5" "${EXECUTIVE_AUDIO}" "yes" "no"
    deploy_worker "watch" "app.ingestion.watch_worker" "1" "DATABASE_URL,WATCH_ALERTS_ENABLED,WATCH_TEST_BROADCASTS_ENABLED,WATCH_KAKAO_ENABLED,WATCH_LLM_ENABLED" "no" "no"
    deploy_worker "notification" "app.ingestion.notification_worker" "2" "${WATCH_KAKAO}" "no" "no"
    deploy_worker "watch-summary" "app.ingestion.watch_summary_worker" "10" "${WATCH_SUMMARY}" "no" "no"
    deploy_worker "topic-report" "app.ingestion.topic_report_worker" "2" "${TOPIC_REPORT}" "no" "no"
    deploy_worker "schedule" "app.ingestion.schedule_worker" "600" "${SCHEDULE}" "yes" "no" "--days=7"
    deploy_worker "review" "app.ingestion.review_worker" "10" "DATABASE_URL" "no" "no"
    ;;
  summary)
    deploy_worker "summary" "app.ingestion.summary_worker" "2" "${OPENROUTER_TEXT}" "no" "no"
    ;;
  meeting)
    deploy_worker "meeting-brief" "app.ingestion.meeting_brief_worker" "60" "${MEETING_BRIEF_TEXT}" "no" "yes"
    ;;
  official)
    deploy_worker "official-minutes" "app.ingestion.official_minutes_worker" "300" "DATABASE_URL,NATIONAL_ASSEMBLY_API_KEY,RAW_DATA_DIR,PROCESSED_DATA_DIR" "yes" "no"
    deploy_worker "official-integration" "app.ingestion.official_integration_worker" "15" "${OPENROUTER_TEXT}" "no" "no"
    ;;
  official-minutes)
    deploy_worker "official-minutes" "app.ingestion.official_minutes_worker" "300" "DATABASE_URL,NATIONAL_ASSEMBLY_API_KEY,RAW_DATA_DIR,PROCESSED_DATA_DIR" "yes" "no"
    ;;
  official-integration)
    deploy_worker "official-integration" "app.ingestion.official_integration_worker" "15" "${OPENROUTER_TEXT}" "no" "no"
    ;;
  executive)
    deploy_worker "executive-caption" "app.ingestion.executive_caption_worker" "5" "${EXECUTIVE_AUDIO}" "yes" "no"
    ;;
  watch)
    deploy_worker "watch" "app.ingestion.watch_worker" "1" "DATABASE_URL,WATCH_ALERTS_ENABLED,WATCH_TEST_BROADCASTS_ENABLED,WATCH_KAKAO_ENABLED,WATCH_LLM_ENABLED" "no" "no"
    ;;
  notification)
    deploy_worker "notification" "app.ingestion.notification_worker" "2" "${WATCH_KAKAO}" "no" "no"
    ;;
  watch-summary)
    deploy_worker "watch-summary" "app.ingestion.watch_summary_worker" "10" "${WATCH_SUMMARY}" "no" "no"
    ;;
  topic-report)
    deploy_worker "topic-report" "app.ingestion.topic_report_worker" "2" "${TOPIC_REPORT}" "no" "no"
    ;;
  schedule)
    deploy_worker "schedule" "app.ingestion.schedule_worker" "600" "${SCHEDULE}" "yes" "no" "--days=7"
    ;;
  review)
    deploy_worker "review" "app.ingestion.review_worker" "10" "DATABASE_URL" "no" "no"
    ;;
  *)
    echo "Unknown target: ${TARGET}" >&2
    exit 2
    ;;
esac
