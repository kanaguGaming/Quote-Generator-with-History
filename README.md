# Quote Generator with History

A Python, HTML, and CSS web application that fetches random quotes from external REST APIs, normalizes the response data, displays the quote in an editorial spotlight view, and stores every fetched quote in a local SQLite database as persistent history.

## Stack

- **Backend & HTTP Server:** Python (`http.server`, `sqlite3`, `requests`, `Jinja2`)
- **Frontend:** Server-rendered HTML5 + CSS3 (zero client-side JavaScript)
- **Database:** SQLite (`data/quotes.db`, created automatically on startup)

## External API Integration

The `quote_api.py` module integrates with two public JSON quote APIs that have distinct response schemas:

- **DummyJSON** (`https://dummyjson.com/quotes/random`) — returns `{"id": ..., "quote": "...", "author": "..."}`
- **ZenQuotes** (`https://zenquotes.io/api/random`) — returns `[{"q": "...", "a": "...", "h": "..."}]`

In **Auto** mode, the client requests DummyJSON first and falls back to ZenQuotes if the primary API fails.

## Project Structure

- `app.py` — HTTP server, routes, and Post-Redirect-Get handlers
- `quote_api.py` — External API requests, validation, normalization, and error handling
- `database.py` — SQLite schema initialization and CRUD/search queries
- `templates/index.html` — Jinja2 HTML template with autoescaping
- `static/styles.css` — Responsive stylesheet
- `tests/test_app.py` — Unit and end-to-end HTTP integration tests

## Running Locally

1. Install dependencies (if not already present):
   ```powershell
   python -m pip install -r requirements.txt
   ```
2. Start the application:
   ```powershell
   python app.py
   ```
3. Open `http://127.0.0.1:8000` in your browser.

## Running Tests

```powershell
python -m unittest discover -s tests -v
```
