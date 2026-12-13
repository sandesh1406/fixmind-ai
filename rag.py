"""BM25 retrieval over uploaded manuals (PDF via PyMuPDF, plus .txt/.md)."""
import re
import threading
from pathlib import Path
import math
from collections import Counter
import db
from config import Config

STOP = set("a an the and or of to in on for with is are was were be by at as it this that from can may should".split())
CHUNK_WORDS, OVERLAP = 140, 30


class BM25:
    """Okapi BM25 with the always-positive (Lucene-style) IDF, so it also works on very small manuals."""
    def __init__(self, corpus, k1=1.5, b=0.75):
        self.k1, self.b = k1, b
        self.tf = [Counter(doc) for doc in corpus]
        self.dl = [len(doc) for doc in corpus]
        self.avgdl = (sum(self.dl) / len(self.dl)) or 1.0
        df = Counter(t for doc in self.tf for t in doc)
        n = len(corpus)
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def get_scores(self, query_tokens):
        scores = []
        for tf, dl in zip(self.tf, self.dl):
            s = 0.0
            for t in query_tokens:
                f = tf.get(t, 0)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            scores.append(s)
        return scores


def tokenize(text):
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOP and len(t) > 1]


class ManualIndex:
    def __init__(self):
        self.lock = threading.Lock()
        self.bm25 = None
        self.chunks = []

    def rebuild(self):
        try:
            rows = db.query("SELECT c.id, c.page_no, c.content, m.original_name AS source FROM manual_chunks c "
                            "JOIN manuals m ON m.id=c.manual_id ORDER BY c.id")
        except db.DBError:
            rows = []
        with self.lock:
            self.chunks = rows
            corpus = [tokenize(r["content"]) for r in rows]
            self.bm25 = BM25(corpus) if corpus and any(corpus) else None
        return len(rows)

    def search(self, query, k=4):
        with self.lock:
            if not self.bm25:
                return []
            toks = tokenize(query)
            if not toks:
                return []
            scores = self.bm25.get_scores(toks)
            order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:k]
            return [{"source": self.chunks[i]["source"], "page": self.chunks[i]["page_no"],
                     "text": self.chunks[i]["content"], "score": round(float(scores[i]), 3)}
                    for i in order if scores[i] > 0]


index = ManualIndex()


class IngestError(Exception):
    pass


def extract_pages(path: Path):
    ext = path.suffix.lower()
    if ext == ".pdf":
        import pymupdf
        try:
            doc = pymupdf.open(path)
        except Exception as e:
            raise IngestError(f"Could not open PDF (corrupt or password-protected?): {e}")
        pages = [(i + 1, p.get_text("text")) for i, p in enumerate(doc)]
        doc.close()
        return pages
    text = path.read_text(encoding="utf-8", errors="ignore")
    return [(1, text)]


def chunk_text(text):
    words = text.split()
    step = CHUNK_WORDS - OVERLAP
    return [" ".join(words[i:i + CHUNK_WORDS]) for i in range(0, max(len(words), 1), step) if words[i:i + CHUNK_WORDS]]


def ingest(path: Path, original_name: str):
    pages = extract_pages(path)
    rows = []
    for page_no, text in pages:
        for ci, ch in enumerate(chunk_text(text)):
            if len(ch.split()) >= 5:
                rows.append((page_no, ci, ch))
    if not rows:
        raise IngestError("No extractable text found. Scanned/image-only PDFs need OCR, which is not supported.")
    with db.transaction() as cur:
        cur.execute("INSERT INTO manuals (filename, original_name, pages, chunk_count) VALUES (%s,%s,%s,%s)",
                    (path.name, original_name, len(pages), len(rows)))
        mid = cur.lastrowid
        cur.executemany("INSERT INTO manual_chunks (manual_id, page_no, chunk_index, content) VALUES (%s,%s,%s,%s)",
                        [(mid, p, c, t) for p, c, t in rows])
    index.rebuild()
    return {"id": mid, "pages": len(pages), "chunks": len(rows)}


def delete_manual(manual_id):
    row = db.query_one("SELECT filename FROM manuals WHERE id=%s", (manual_id,))
    if not row:
        return False
    db.execute("DELETE FROM manuals WHERE id=%s", (manual_id,))
    try:
        (Config.MANUAL_DIR / row["filename"]).unlink(missing_ok=True)
    except OSError:
        pass
    index.rebuild()
    return True
