# Document Parser Agent

Upload a document and an AI agent checks it for problems. It works out the file type, reads the content, runs the
checks for that type, and reports **Pass**, **Fail** or **Incomplete** with what is wrong and where.

Built with Python, Streamlit, OpenAI's GPT-6 Luna, NVIDIA's open Nemotron models as a free backup, and RapidOCR.

**Try it online: https://document-parser-agent.streamlit.app/**

No files of your own? The app comes with sample documents. Under **Try sample documents (v2)**, pick one or more, such as
`good.pdf` and `faulty.pdf`, then click **Check documents**. There are PDF, Word, Excel, CSV and image samples, all made up.

## Setup

You need Python 3.12 and at least one API key:

- [OpenAI](https://platform.openai.com/api-keys): the main model. It is paid, at about $0.12 per 1,000 calls in our tests.
- [NVIDIA](https://build.nvidia.com/settings/api-keys): the free backup, used if OpenAI fails or has no key.

```
git clone https://github.com/SyedSameerRizvi/Document-Parser-Agent.git
cd Document-Parser-Agent
python -m venv .venv
.venv\Scripts\activate          (Mac/Linux: source .venv/bin/activate)
pip install -r requirements.txt
```

Create a file named `.env` in this folder with your keys in it (Git ignores this file):

```
OPENAI_API_KEY=your-key-here
NVIDIA_API_KEY=your-key-here
```

Then start the app:

```
streamlit run app.py
```

Under **Try sample documents (v2)**, select `good.pdf` and `faulty.pdf`, then click **Check documents** to compare
results without uploading anything. The picker includes all files in `samplesv2/`, including Word documents,
images and spreadsheets. You can also check samples alongside your own uploads.

Click a file in the list to open it next to its results, with each issue marked in red
and numbered to match the list. Items to review are orange. **Clear** removes the files and results, and the
button at the top right switches between light and dark mode. Each issue also
says why it is a problem.

The original `samples/` test files have these expected results. The `good` files pass.

| Sample | What is wrong with it |
|---|---|
| `faulty.pdf` | Missing section, wrong order, no logo, expired, conflicting reference numbers |
| `faulty_scan.pdf` | The same problems in a scan, where the text has to be read from a picture |
| `faulty_school_agreement.pdf` | No header or footer on page 2, misspelled client name, one-year term is over (to review) |
| `faulty_wrong_template.pdf` | Does not follow the company template, no date, expired offer |
| `faulty.docx` | Placeholders, tracked change, comment, expired, conflicting policy numbers |
| `faulty_proposal.docx` | Unfinished draft with placeholders, a deleted sentence and a comment, no date or author |
| `faulty_minutes.docx` | Two dates for one meeting, chair's name spelled two ways, open comment |
| `faulty.xlsx`, `faulty.csv` | Empty cell, duplicate row, wrong total, expired |
| `faulty_certificates.xlsx` | Two sheets: expired certificates, empty cell, duplicate row, wrong total |
| `faulty_expenses.csv` | Wrong subtotal and total, missing amount, no issuer |
| `faulty.png`, `faulty_no_date.jpg`, `faulty_delivery.jpg`, `faulty_poster.png` | No date stamp |
| `faulty.jpg`, `faulty_badge.png`, `faulty_label.jpg`, `faulty_extinguisher.jpg`, `faulty_parking_permit.png`, `faulty_first_aid.jpg` | The date has passed |
| `blank.docx`, `faulty_damaged.xlsx`, `wrong_extension.pdf` | Blank, damaged, and a PNG named as a PDF |

## What it checks

| File type | Checks |
|---|---|
| All | Expired dates; missing title, date, or author/issuer; conflicting names, dates or reference numbers; blank, damaged or wrongly named files |
| PDF | Missing sections, wrong section order, missing or wrong logo, missing header or footer, compared with the company template |
| PNG / JPG | No date stamp anywhere in the image, or an expired one |
| DOCX | Unresolved comments, tracked changes, placeholder text |
| XLSX / CSV | Empty required cells, duplicate rows, wrong totals |

## How it works

1. `checks.py` opens the file and finds its real type from its contents, not its name.
2. `agent.py` reads the text in images, scanned pages and pictures with RapidOCR, which runs on your own computer. If
   an image seems to have no date, it looks again at four enlarged parts and then asks a vision model.
3. The AI reads the document and chooses which check tools to call. It then submits the title, issuer, date and any
   conflicting details.
4. Python runs any check the AI skipped, so none are missed.
5. Python confirms that each value the AI reports really is in the document, and points out similar reference numbers
   the AI may have overlooked. The AI then double-checks each conflict.

Exact work (dates, totals, duplicates, tracked changes) is done by Python. The model does the work that needs judgement.

**Results:** any confirmed issue is a Fail. Anything uncertain is listed under "Needs review" and does not fail the
document. If the AI could not finish, the result is Incomplete, never Pass.

## Which models it uses

The models were compared on 26 short made-up documents with known answers: 13 with a conflict, and 13 without one or
with a missing detail. Each document was read twice.

| Model | Correct | Average time | Cost per 1,000 calls |
|---|---|---|---|
| **GPT-6 Luna, medium reasoning** | **50 / 52** | **2.1 s** | **$0.12** |
| GPT-6 Luna, low reasoning | 49 / 52 | 1.5 s | $0.08 |
| GPT-6.1 Terra | 48 / 52 | 2.4 s | $0.85 |
| GPT-5.4 mini | 48 / 52 | 2.0 s | $0.93 |
| Nemotron 3 Ultra 550B | 48 / 52 (one lost to the rate limit) | 1.8 s | free, with a limit per minute |
| GPT-6.2 Sol | 46 / 52 | 2.2 s | $1.49 |

| Job | Main | Backups, in order |
|---|---|---|
| Choosing checks, reading documents, confirming conflicts | GPT-6 Luna | Nemotron 3 Ultra, Nemotron 3.5 Super VL |
| Reading text in images | RapidOCR, on your computer | GPT-6 Luna, Nemotron 3.5 Super VL, Nemotron 3 Nano Omni |

"What the agent did" in the app shows which model read each document.

## Rules it follows

- Numeric dates are read day first: `03/04/2027` is 3 April 2027. Dates that could be read two ways are noted.
- An old date only fails a document when it is labelled as an expiry or validity date.
- Every spreadsheet column is required unless its header contains "(optional)".
- The title and author can come from the file's properties. The date can't, because every file has a "created" date.
- To add a PDF template, add it to the list in `template.json`, with its logo as an image file. Each PDF is compared with
  the template whose title it contains.
- Blank rows separate the tables on a spreadsheet sheet.

## Tests

```
python -m pytest tests/test_app.py        (checks the built-in sample picker offline)
python -m pytest tests/test_checks.py     (fast, no API key needed)
python -m pytest tests/test_preview.py    (fast, checks the highlighting)
python -m pytest tests/test_live.py       (runs the real agent on every sample)
```

`python make_samples.py` rebuilds the sample files. All of them are made up.

## Limitations

- The AI can still miss a conflict or misread an unusual document. Check important documents by eye.
- The text of each document, and any image that seems to have no date, is sent to OpenAI or NVIDIA, so do not use
  confidential documents.
- NVIDIA's image models were not working when this was built (December 2026), so those two image backups have only been
  tested with simulated replies.
- NVIDIA's free API allows a limited number of requests per minute. The app waits and tries again when it is reached.
- Word files are shown as simple text next to the results, without their full layout. For long files, the view shows up to
  20 PDF pages or 300 spreadsheet rows, starting with those that have issues.
- Only the first 50 scanned pages of a PDF are read. If there are more, the result is Incomplete.
