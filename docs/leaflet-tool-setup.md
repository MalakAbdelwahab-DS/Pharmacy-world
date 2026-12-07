# Leaflet tool: setup

A separate private website. Pharmacists sign in with their name and an access code, type the Leaflet ID,
photograph the leaflet (both sides), and the AI fills the Leaflet tab in English and Arabic. They check
each section and confirm; the tool writes Checked By / Checked At. Photos go to a Google Drive folder
(one folder per Leaflet ID) and the folder link goes in "Insert photo reference (optional)".

Code: `backend/leaflet_tool/`. Google side: `backend/leaflet_tool/google_apps_script.js`.

## 1. Google Sheet and photo folder (the Google account that will own them)

1. Upload the product sheet to Google Drive. Open it → **File → Save as Google Sheets**.
   The tool writes to a Google Sheet, not an .xlsx. You can download it as Excel any time
   (File → Download → Microsoft Excel). Keep the tab name **Leaflet** and its header row.
2. Copy the sheet ID: the part of the link between `/d/` and `/edit`.
3. Create a Drive folder, e.g. "Leaflet photos". Open it and copy the folder ID: the part after `/folders/`.

## 2. Apps Script (saves photos and writes the sheet, as you)

1. Go to <https://script.google.com> → **New project**. Name it "Leaflet tool".
2. Delete what's in `Code.gs` and paste all of `google_apps_script.js`. Save.
3. **Project Settings** (gear) → **Script properties** → add:
   - `SECRET`: a long random password (e.g. 30 random letters and numbers). Keep it for step 3.
   - `FOLDER_ID`: from 1.3
   - `SHEET_ID`: from 1.2
4. **Deploy → New deployment** → type **Web app** → Execute as **Me** → Who has access **Anyone** → Deploy.
   Allow the permissions it asks for (Drive and Sheets). Copy the **Web app URL**.
5. If the sheet ever changes (a new Excel file from Dr. Sakher), only change `SHEET_ID` in step 3.
   No redeploy needed.

## 3. Render (the website)

1. Render → **New → Web Service** → this repository.
   - Branch: `main` (or `leaflet-tool` until it is merged) · Root directory: `backend`
   - Build: `pip install poetry && poetry config virtualenvs.in-project true && poetry install --only main --no-root`
   - Start: `poetry run uvicorn leaflet_tool.main:app --host 0.0.0.0 --port $PORT`
   - Plan: Free · Health check path: `/health`
2. Environment variables:
   - `PYTHON_VERSION` = `3.12.7`
   - `TOOL_ACCESS_CODE`: the code pharmacists type
   - `TOOL_SECRET`: any long random string (signs the sign-in cookie)
   - `ANTHROPIC_API_KEY`: the same key as the main API
   - `APPS_SCRIPT_URL`: from 2.4
   - `APPS_SCRIPT_SECRET`: the `SECRET` from 2.3
   - Optional: `LEAFLET_MODEL` (default `claude-sonnet-5-5`)
3. Deploy, open the `…onrender.com` link, sign in, and try one leaflet.

The free plan sleeps after 15 minutes without use; the first visit after that takes about 30–50 seconds.

## Notes

- Saving the same Leaflet ID again replaces that row (the tool warns first). Photos are added to the
  same Drive folder, numbered after the existing ones.
- A row is written as a draft (no Checked By) as soon as the leaflet is read, and completed on confirm.
  The website importer only publishes rows with Checked By and Checked At.
- Arabic is copied from the leaflet when it has Arabic, otherwise translated with `app/glossary.json`.
  Translations that lose or add a number are rejected and left for the pharmacist to write.
