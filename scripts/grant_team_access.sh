#!/usr/bin/env bash
# ==============================================================================
# Give team members least-privilege access to verify and test the deployment (Rubric B4).
#
#   ./scripts/grant_team_access.sh --invite shahd@gmail.com omar@outlook.com  # invite as guests + grant
#   ./scripts/grant_team_access.sh shahd@msa.edu.eg omar@msa.edu.eg          # grant (already in directory)
#   ./scripts/grant_team_access.sh --revoke shahd@msa.edu.eg omar@msa.edu.eg # remove after grading
#   ./scripts/grant_team_access.sh <object-id> <object-id>   # if email lookup is blocked: each member runs
#        az ad signed-in-user show --query id -o tsv   (in the same directory) and sends you the result
#
# Roles (each on the narrowest scope that works):
#   Reader                              resource group     see every resource, metric, alert and log
#   Virtual Machine Contributor         VM scale set       start / stop VMs, run-command checks
#   Cognitive Services OpenAI User      Azure OpenAI       run calibration (embeddings) from Cloud Shell
#   Storage Blob Data Contributor       storage account    read datasets, upload benchmark results
# Not granted: Owner/Contributor, changing network/IAM/autoscale, Redis data access (they use the API).
# ==============================================================================
set -euo pipefail

RESOURCE_GROUP="${RESOURCE_GROUP:-rg-cs489-semcache}"
MODE="grant"
INVITE="false"
while [[ "${1:-}" == --* ]]; do
  case "$1" in
    --revoke) MODE="revoke" ;;
    --invite) INVITE="true" ;;
    *) echo "Unknown option $1" >&2; exit 1 ;;
  esac
  shift
done
if [[ $# -lt 1 ]]; then
  echo "Usage: $0 [--revoke] <email-or-object-id> [<email-or-object-id> ...]" >&2
  exit 1
fi

RG_ID="$(az group show -n "${RESOURCE_GROUP}" --query id -o tsv)"
VMSS_ID="$(az vmss list -g "${RESOURCE_GROUP}" --query "[0].id" -o tsv)"
AOAI_ID="$(az cognitiveservices account list -g "${RESOURCE_GROUP}" --query "[0].id" -o tsv)"
ST_ID="$(az storage account list -g "${RESOURCE_GROUP}" --query "[0].id" -o tsv)"

ROLES=(
  "Reader|${RG_ID}"
  "Virtual Machine Contributor|${VMSS_ID}"
  "Cognitive Services OpenAI User|${AOAI_ID}"
  "Storage Blob Data Contributor|${ST_ID}"
)

find_user() {
  local email="$1" oid=""
  # An object ID (GUID) needs no directory lookup: works even when students can't search the directory.
  if [[ "${email}" =~ ^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$ ]]; then
    echo "${email}"; return
  fi
  # Same university tenant: the email is usually the user principal name.
  oid="$(az ad user show --id "${email}" --query id -o tsv 2>/dev/null || true)"
  # Guest accounts: match on the mail attribute instead.
  if [[ -z "${oid}" ]]; then
    oid="$(az ad user list --filter "mail eq '${email}'" --query "[0].id" -o tsv 2>/dev/null || true)"
  fi
  echo "${oid}"
}

invite_guest() {
  # Microsoft Graph B2B invitation: creates the guest user now (role assignments can be made at once)
  # and emails them a link; access starts when they accept it.
  local email="$1" body out
  body="$(printf '{"invitedUserEmailAddress":"%s","inviteRedirectUrl":"https://portal.azure.com","sendInvitationMessage":true}' "${email}")"
  if out="$(az rest --method post --url "https://graph.microsoft.com/v1.0/invitations" --body "${body}" \
              --headers "Content-Type=application/json" --query "invitedUser.id" -o tsv 2>&1)" && [[ -n "${out}" ]]; then
    echo "${out}"
  else
    echo "[invite failed] ${email}: ${out}" >&2
    return 1
  fi
}

MISSING=()
for EMAIL in "$@"; do
  OID="$(find_user "${EMAIL}")"
  if [[ -z "${OID}" && "${INVITE}" == "true" && "${MODE}" == "grant" ]]; then
    if OID="$(invite_guest "${EMAIL}")"; then
      echo "[invite] ${EMAIL}: guest invitation sent (they must accept the email before signing in)"
      sleep "${INVITE_WAIT:-15}"   # let the new guest object replicate before assigning roles
    else
      OID=""
    fi
  fi
  if [[ -z "${OID}" ]]; then
    MISSING+=("${EMAIL}")
    echo "[skip] ${EMAIL}: not found in this directory (see guest invite steps below)"
    continue
  fi
  echo "[${MODE}] ${EMAIL} (object id ${OID})"
  for ENTRY in "${ROLES[@]}"; do
    ROLE="${ENTRY%%|*}"; SCOPE="${ENTRY#*|}"
    if [[ -z "${SCOPE}" ]]; then
      echo "   - ${ROLE}: resource not found in ${RESOURCE_GROUP}, skipped"
      continue
    fi
    if [[ "${MODE}" == "grant" ]]; then
      if OUT="$(az role assignment create --assignee-object-id "${OID}" --assignee-principal-type User \
                  --role "${ROLE}" --scope "${SCOPE}" -o none 2>&1)"; then
        echo "   + ${ROLE}  on  ${SCOPE##*/}"
      elif grep -qi "exists" <<< "${OUT}"; then
        echo "   = ${ROLE}  on  ${SCOPE##*/} (already assigned)"
      else
        echo "   ! ${ROLE}  on  ${SCOPE##*/}: ${OUT}" >&2
      fi
    else
      az role assignment delete --assignee "${OID}" --role "${ROLE}" --scope "${SCOPE}" -o none 2>/dev/null \
        && echo "   - removed ${ROLE}  on  ${SCOPE##*/}" || echo "   = ${ROLE}  on  ${SCOPE##*/} (was not assigned)"
    fi
  done
done

if (( ${#MISSING[@]} > 0 )); then
  cat <<EOF

Not added: ${MISSING[*]}
- If you didn't use --invite: run again with --invite to send them guest invitations.
- If the invitation failed with "Authorization_RequestDenied" / "not allowed": your directory only lets
  admins invite guests. Try Portal -> Microsoft Entra ID -> Users -> New user -> Invite external user;
  if that is blocked too, ask the directory admin (university IT) to invite them.
EOF
fi

echo
echo "Role assignments on ${RESOURCE_GROUP} and its resources (screenshot for B4):"
az role assignment list --resource-group "${RESOURCE_GROUP}" --include-inherited false \
  --query "[?principalType=='User'].{user:principalName, role:roleDefinitionName, scope:scope}" -o table 2>/dev/null \
  | sed -E 's#/subscriptions/[^ ]*/resourceGroups/#rg:/#'
