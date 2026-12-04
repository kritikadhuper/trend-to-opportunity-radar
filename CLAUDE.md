# Trend-to-Opportunity Radar — rules for Claude Code

## Project
Market-intelligence tool for Indian D2C skincare: Google Trends demand signals + consumer feedback
-> ranked, evidence-linked opportunities. Python calculates; the LLM only explains.
See docs/problemStatement.md and docs/data-sources.md.

## About me
I'm a beginner building this for my portfolio. I must be able to explain every line in an interview.

## Rules
1. Never open, read, print, or edit .env. Load keys only with os.getenv() after load_dotenv().
2. Never print an API key or a request URL that contains one.
3. Never run git add, commit, or push. I do those myself.
4. Do only the step I ask for. No extra files, no "improvements" to other files.
5. Never invent data. Test data goes in tests/fixtures/ with FAKE in the file name.
6. Don't say something works unless you ran it and showed me the output.
7. Code calculates every number. Never hardcode a result.
8. Ask before installing any package; add it to requirements.txt.
9. 9. Google Trends comes from SerpApi (config/sources.yaml trends_source: serpapi) or a manual download (trends_source: manual). Always describe the source that was actually used. Only call Trends "automated" for data that a successful SerpApi fetch produced; manual CSVs stay labelled manual.
