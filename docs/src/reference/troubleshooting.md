# Troubleshooting

Problems with running the chain — the feeds, the review page, scheduling, FreshRSS — are in the
[RUNBOOK](https://github.com/pjastam/ResearchVault/blob/main/RUNBOOK.md#when-something-goes-wrong). This page covers the individual tools.

| Problem | Possible cause | Solution |
|---|---|---|
| Zotero MCP returns no results | Zotero is not open | Start Zotero and check `http://localhost:23119/` |
| Local API not available | Setting not checked | Zotero → Settings → Advanced → enable local API |
| `zotero-mcp` not found | uv path not in shell | Add `~/.local/bin` to `$PATH` in `~/.zshrc` |
| Semantic search returns no results | Database not initialized | Run `zotero-mcp update-db` |
| Claude Code does not see the MCP tool | Configuration file missing | Check `~/.claude/claude_desktop_config.json` |
| Ollama not responding | Service not started | Run `ollama serve` or `brew services start ollama` |
| yt-dlp returns no subtitles | Video has no (auto-)subtitles | Try `--sub-lang en` or check whether the video has subtitles at all |
| whisper-cpp gives an error | Model not yet downloaded | Wait for the first download, or check disk space |
| Whisper transcription is inaccurate | Low audio quality or incorrect language detection | Use `--model medium` for better quality, or specify the language explicitly with `--language nl` or `--language en` if automatic detection picks the wrong language |
| 👎 button in NNW doesn't work | JavaScript not enabled | NetNewsWire → Settings → Article Content → enable "Enable JavaScript" |
| Background job does not start after a reboot | macOS Background Task Management blocks it | System Settings → General → Login Items & Extensions → Allow in the Background → enable the entry for the job |
| NetNewsWire does not sync across devices | No FreshRSS account connected | NetNewsWire → Settings → Accounts → FreshRSS; the API URL is `<FreshRSS address>/api/greader.php` with the API password from FreshRSS → Profile → API Management |
