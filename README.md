# Universal Company Contact Scraper

A Python-based smart contact extractor for publicly available company information on static and JavaScript-rendered web pages. It combines Requests and BeautifulSoup with a Playwright browser fallback, specialized directory parsing, and structured-data extraction.

## Features

- Fast static HTML scraping with Requests
- JavaScript-rendered page and iframe support with Playwright
- Automatic browser fallback when static extraction is incomplete
- Specialized NFRC member-page extraction
- Structured data extraction from JSON-LD
- Company name, email, telephone, contact-person, and address extraction
- Cloudflare-protected email decoding
- Multiple input URLs from a text file
- Duplicate input removal while preserving order
- CSV export with per-record status reporting
- UTF-8-compatible output for spreadsheet applications
- CSV file-lock protection with a timestamped fallback file
- Clear handling of HTTP, browser, and extraction failures

This version extracts data from each URL supplied in `companies.txt`, including accessible frames on rendered pages. It does not recursively crawl other internal pages discovered on a website.

## How It Works

```text
companies.txt
      |
      v
Normalize and remove duplicate URLs
      |
      v
Load page with Requests
      |
      v
Run specialized NFRC or generic HTML/JSON-LD extraction
      |
      v
Is the static result incomplete or the site known to be dynamic?
      |
      +-- No --> Finalize result
      |
      +-- Yes --> Render page and accessible frames with Playwright
                         |
                         v
                  Merge the best available fields
                         |
                         v
              output/company_contacts.csv
```

For generic pages, the scraper checks labels, metadata, headings, JSON-LD, `mailto:` and `tel:` links, visible text, `<address>` elements, and UK postcode patterns. Playwright is started only when the static result needs a browser fallback (or for a known dynamic directory).

## Requirements

- Python 3.9 or newer recommended
- Internet access
- Chromium installed through Playwright

## Installation

Clone or download the repository, open a terminal in its root directory, and optionally create a virtual environment.

### macOS/Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium
```

### Windows (PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py -m playwright install chromium
```

If the `py` launcher is unavailable, use:

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
```

## Usage

Add one public company or directory URL per line to `companies.txt`. Blank lines and lines beginning with `#` are ignored. URLs without an `http://` or `https://` prefix are treated as HTTPS URLs.

```text
# Add one public company or directory URL per line.

https://www.nfrc.co.uk/member/a-armstrong-roofing-ltd.html
https://www.nfrc.co.uk/member/a-c-whyte-co-ltd.html
```

Run the scraper on macOS/Linux:

```bash
python3 -u scraper.py
```

Run it on Windows:

```powershell
py -u scraper.py
```

If `py` is unavailable:

```powershell
python -u scraper.py
```

The scraper prints each result and a final summary in the terminal.

## Output

Results are written to:

```text
output/company_contacts.csv
```

The CSV contains these columns:

| Column | Description |
| --- | --- |
| `company` | Extracted company or organization name |
| `email` | First suitable public email address found |
| `telephone` | Public phone number(s), with up to three on generic pages |
| `contact` | Extracted contact-person name when available |
| `address` | Extracted public postal or business address |
| `website` | Input URL that was processed |
| `status` | `success`, partial/no-data status, or an error description |

If `company_contacts.csv` is open in another application and cannot be overwritten, the scraper saves the data to a timestamped file in the same directory. Generated CSV files are excluded from version control.

## Limitations

No universal scraper can guarantee extraction from every website. Results may be incomplete or unavailable because of:

- CAPTCHA, anti-bot protections, or rate limits
- Login-required or access-controlled pages
- Unusual or highly interactive JavaScript applications
- Session-dependent directory results
- Information that is not publicly available
- Changed or unconventional HTML structures
- `robots.txt`, Terms of Service, or other website restrictions
- Regional formatting that does not match the current extraction heuristics

The scraper does not bypass CAPTCHA, authentication, access controls, or anti-bot systems.

## Responsible Use

This project is intended only for extracting information that websites make publicly accessible. Before scraping a website, users are responsible for respecting its Terms of Service, `robots.txt` where applicable, reasonable request rates, privacy and data-protection regulations, and all applicable laws. Do not use the tool to collect restricted, private, or sensitive information.

## Technologies

- Python
- Requests
- BeautifulSoup4
- Playwright
- Regular expressions
- HTML and JSON-LD parsing
- Browser automation
- CSV

## Future Improvements

- Relevant internal-page discovery with configurable crawl depth
- Better confidence scoring
- Improved address and contact-person detection
- Concurrent scraping with per-domain rate limiting
- Command-line arguments and configurable retry behavior
- JSON and Excel export
- Domain-specific parser plugins
- Automated unit and integration tests

## Author

**Rasheduzzaman Rochi**  
Computer Science and Engineering  
Independent University, Bangladesh

## License

This project is available under the [MIT License](LICENSE).
