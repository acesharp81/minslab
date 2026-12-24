#!/usr/bin/env bash
# Append only the keys explicitly enabled for free speech recognition.
set -euo pipefail
source_file=$1
output=$2
image=$3
awk -F= '
  $1=="FREE_STT_PROVIDERS" || $1=="EXECUTIVE_AUDIO_CHUNK_SECONDS" ||
  $1=="GROQ_API_KEY" || $1=="GEMINI_API_KEY" ||
  $1=="CLOUDFLARE_ACCOUNT_ID" || $1=="CLOUDFLARE_API_TOKEN" {
    values[$1]=substr($0,index($0,"=")+1)
  }
  END {
    providers=values["FREE_STT_PROVIDERS"]
    gsub(/[[:space:]]/,"",providers)
    print "FREE_STT_PROVIDERS=" providers
    if (values["EXECUTIVE_AUDIO_CHUNK_SECONDS"]!="") print "EXECUTIVE_AUDIO_CHUNK_SECONDS=" values["EXECUTIVE_AUDIO_CHUNK_SECONDS"]
    n=split(providers,list,",")
    for(i=1;i<=n;i++) {
      if(list[i]=="gemini") print "GEMINI_API_KEY=" values["GEMINI_API_KEY"]
      if(list[i]=="groq") print "GROQ_API_KEY=" values["GROQ_API_KEY"]
      if(list[i]=="cloudflare") {
        print "CLOUDFLARE_ACCOUNT_ID=" values["CLOUDFLARE_ACCOUNT_ID"]
        print "CLOUDFLARE_API_TOKEN=" values["CLOUDFLARE_API_TOKEN"]
      }
    }
  }
' "$source_file" >> "$output"
# Verify support in the target image before stopping any working collector.
docker run --rm --network none --env-file "$output" "$image" python -c '
from app.config import get_settings
from app.services.free_transcription import configured
s=get_settings()
enabled={v.strip() for v in s.free_stt_providers.split(",") if v.strip()}
if s.mistral_api_key or not enabled or set(configured(s)) != enabled:
    raise SystemExit("Free STT configuration incomplete. Existing workers preserved.")
'
