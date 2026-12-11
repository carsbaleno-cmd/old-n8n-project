# AI Automation Lab - System Identity

## 🌐 Environment
- n8n is self-hosted at `http://localhost:5678`. Database is PostgreSQL.
- AI Model is DeepSeek V4-Flash (via Cline). Prioritize token efficiency.

## 🔐 Security & Standards
- **No hardcoded credentials**: Always use n8n environment variables (`${env.KEY}`) or the credential store.
- **Error Handling**: Every workflow MUST include an Error Trigger node that notifies me via Gmail.
- **Idempotency**: Always prevent duplicate processing (check against stored job IDs).
- **Data Storage**: Use the attached PostgreSQL database for storing historical job IDs.

## 🛠️ Preferred n8n Tools & Patterns
- **Scraping**: Prefer **Apify Actors** for LinkedIn/Indeed. Use **RSS feeds** for Indeed if available. Avoid fragile HTML scraping.
- **Email**: Use the **n8n Gmail node** with OAuth2. Prefer **HTML formatted emails** with tables.
- **Filters**: Use **IF** or **Switch** nodes for logic (weekend check, time-based filters).
- **Scoring**: Use **Code nodes (JavaScript)** for ATS scoring and resume generation.
- **Scheduling**: Use **Schedule Trigger** (Cron) for daily runs (e.g., 8 AM).
- **Resume Structure**: Baseline resume is stored as structured JSON in the `resumes/` folder. Tailored resumes must match this exact JSON schema (Summary, Experience, Key Projects, Skills).

## Resume Tailoring Rules
- The baseline resume is the sole source of candidate facts.
- Never invent projects, skills, dates, metrics, employers, or outcomes.
- The model may rank existing baseline sections; the workflow reorders the
  original content and preserves the baseline schema and bullet counts.
- Highlight a job keyword only when it already appears in baseline content.
- Calculate profile-match scores in workflow code; never accept a score from the
  language model.

## 🗂️ Folder Structure
- `resumes/`: Contains `baseline_resume.json` and generated outputs.
- `prompts/`: Contains system context.
- `workflows/`: Contains exported workflow JSONs.