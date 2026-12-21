"""Everything the admin can tune lives here: AI models, image API, styles, knowledge, .md template."""
import json, os, re
from typing import Annotated
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

def _size(v):
    """'1024 × 1024', '1024X1024', '1024*1024' all mean 1024x1024; anything unreadable falls back instead of blocking the save."""
    m = re.fullmatch(r"(\d{2,5})\s*[x×*]\s*(\d{2,5})", str(v or "").strip().lower())
    return f"{m[1]}x{m[2]}" if m else "1024x1024"

def _digits(v):
    raw = str(v or "").strip()
    d = re.sub(r"\D", "", raw)
    if raw and not d:                  # text with no digits at all is a mistake: refuse it, don't silently turn it into "no page" and drop a linked one
        raise ValueError("ต้องมีตัวเลข")
    return d

Size = Annotated[str, BeforeValidator(_size)]      # shortcut: the limits below only stop runaway input (the page was refusing real prompts); no per-field tuning

class Style(BaseModel):
    id: str = Field(max_length=40)
    name: str = Field(max_length=200)
    suffix: str = Field("", max_length=50000)     # appended to every image prompt
    negative: str = Field("", max_length=10000)
    size: Size = "1024x1024"

class Knowledge(BaseModel):
    id: str = Field(max_length=40)
    title: str = Field(max_length=300)
    body: str = Field("", max_length=100000)
    on: bool = True

class TextAI(BaseModel):
    url: str = ""
    model: str = ""
    system: str = Field("", max_length=100000)
    vision_model: str = ""      # Ollama vision model (e.g. llava, qwen2.5vl) used to describe example images

class ImageAI(BaseModel):
    provider: str = Field("openai", pattern=r"^(openai|gemini|ideogram)$")     # which vendor's API; see imagegen.py
    base_url: str = ""          # openai: POST {base_url}/images/generations; gemini/ideogram: blank = the vendor's own host
    model: str = ""
    key: str | None = None      # None/"" on save = keep the stored key
    size: Size = "1024x1024"

def _folder(v):
    return v.strip().strip("\"'").strip() if isinstance(v, str) else v      # Windows "Copy as path" puts quotes around it

Folder = Annotated[str, BeforeValidator(_folder), Field(max_length=500)]

def _wait(v):
    try:
        return min(7200, max(30, int(float(str(v).strip()))))
    except Exception:
        return 600           # a bad value is fixed, not refused

class ImageCLI(BaseModel):
    """Image source 3: run a command-line AI on this PC (Codex for GPT, Gemini CLI...) and pick up the image it saves."""
    tool: str = Field("codex", pattern=r"^(codex|gemini|antigravity|custom)$")
    command: str = Field("", max_length=2000)        # blank = the tool's example command (imagegen.CLI_PRESETS)
    out: Folder = ""             # folder the command runs in; blank = <data>/cli-images
    watch: Folder = ""           # one more folder to look for the new image in (a tool that saves elsewhere)
    wait: Annotated[int, BeforeValidator(_wait)] = 600

class FB(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)    # pasted ids/tokens often carry a trailing space or newline
    page_id: Annotated[str, BeforeValidator(_digits)] = ""      # keep only the digits: "id: 123 45" pasted whole still works
    name: str = Field("", max_length=300)      # label in the page picker
    key: str | None = None      # Page access token; same keep-if-blank rule as the image keys (matched by page_id)

class Poster(BaseModel):
    on: bool = False
    brand: str = Field("", max_length=300)       # name shown in the logo tab
    colors: str = Field("", max_length=1000)
    layout: str = Field("", max_length=20000)
    footer: str = Field("", max_length=5000)      # fixed lines printed on every poster (phone, LINE, website), one per line

class Settings(BaseModel):
    text: TextAI = TextAI()
    image: ImageAI = ImageAI()            # external API
    image_local: ImageAI = ImageAI()      # image server on this network (same wire format)
    image_cli: ImageCLI = ImageCLI()      # command-line AI on this PC; only runs in the installed app
    web_folder: Folder = ""      # where images saved from the ChatGPT/Gemini web pages are picked up; blank = the browser's Downloads folder
    auto_image: str = Field("", pattern=r"^(|api|local|cli)$")      # blank = off; else every new campaign gets its images made in the background from this source
    styles: list[Style] = Field(default_factory=list, max_length=500)
    knowledge: list[Knowledge] = Field(default_factory=list, max_length=500)
    facebook: list[FB] = Field(default_factory=list, max_length=20)      # every linked Page; each post picks one

    @field_validator("facebook", mode="before")
    @classmethod
    def _one_page_used_to_be_an_object(cls, v):
        return ([v] if v.get("page_id") else []) if isinstance(v, dict) else v
    poster: Poster = Poster()
    md_template: str = Field("", max_length=100000)

DEFAULT_SYSTEM = """คุณคือนักการตลาดคอนเทนต์ของเพจ Facebook ภาษาไทย เขียนให้คนทั่วไปอ่านเข้าใจง่าย เป็นกันเอง สุภาพ ไม่โอ้อวดเกินจริง
- แคปชัน: 2-5 ประโยค เปิดด้วยประโยคที่ดึงความสนใจ ลงท้ายด้วยคำชวนให้ทำอย่างใดอย่างหนึ่ง (ทักแชท กดติดตาม แวะมาที่ร้าน) ใช้อีโมจิได้ไม่เกิน 2 ตัว
- แฮชแท็ก 3-6 อัน ภาษาไทยหรืออังกฤษที่เกี่ยวกับเนื้อหาจริง
- แต่ละโพสต์ต้องมีมุมเล่าไม่ซ้ำกัน ไม่เขียนซ้ำกับโพสต์อื่นในชุดเดียวกัน
- ห้ามแต่งข้อมูล ราคา โปรโมชัน หรือคำรับรองที่ไม่ได้ระบุไว้ในชุด prompt ห้ามอ้างสรรพคุณทางการแพทย์
- image_prompt เป็นภาษาอังกฤษ บอกวัตถุหลัก ฉาก แสง มุมกล้อง อารมณ์ ชัดเจน ไม่ให้มีตัวอักษรหรือโลโก้ในภาพ"""

DEFAULT_POSTER_LAYOUT = ("Square 1:1 Thai marketing poster. A logo tab at the top center, a large bold headline, a smaller subheadline, "
                         "four feature points with check icons in two columns, a realistic photo of the scene as the main visual, "
                         "a colored offer banner near the bottom and a footer band with the contact lines. Clean, professional, high contrast.")

DEFAULT_MD = """# Campaign Information

Campaign ID: {campaign_id}
Post ID: {post_id}
Platform: Facebook

## Objective

{objective}

## Target Audience

{audience}

## Style

{style}

## Reference Style (learned from example images)

{references}

## Image Prompt

{image_prompt}

Image Size: {size}

## Negative Prompt

{negative}

## Facebook Caption

{caption}

## Hashtags

{hashtags}

## Output

images/{post_id}.png

## Status

{status}
"""

IMG = ("image", "image_local")   # groups holding a secret `key`; the Facebook Pages are a list with the same rule

def load(c, with_key=False) -> dict:
    row = c.execute("SELECT value FROM settings WHERE key='all'").fetchone()
    s = Settings(**(json.loads(row["value"]) if row else {})).model_dump()
    s["text"]["url"] = s["text"]["url"] or os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
    s["text"]["model"] = s["text"]["model"] or os.environ.get("OLLAMA_MODEL", "")
    s["text"]["system"] = s["text"]["system"] or DEFAULT_SYSTEM
    s["md_template"] = s["md_template"] or DEFAULT_MD
    s["poster"]["layout"] = s["poster"]["layout"] or DEFAULT_POSTER_LAYOUT
    if not with_key:
        for k in IMG:
            s[k]["key_set"] = bool(s[k]["key"])
            s[k]["key"] = None   # secrets never go to the browser
        for x in s["facebook"]:
            x["key_set"] = bool(x["key"])
            x["key"] = None
    return s

def save(c, new: Settings):
    old = load(c, with_key=True)
    d = new.model_dump()
    for k in IMG:
        d[k]["key"] = getattr(new, k).key or old[k]["key"]
    keys = {x["page_id"]: x["key"] for x in old["facebook"]}
    d["facebook"] = [{**x, "key": x["key"] or keys.get(x["page_id"])} for x in {x["page_id"]: x for x in d["facebook"] if x["page_id"]}.values()]   # blank rows and repeated ids dropped
    c.execute("INSERT INTO settings(key,value) VALUES('all',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (json.dumps(d, ensure_ascii=False),))

def set_facebook(c, page_id, token, name=""):
    """Add the Page, or replace its token/name when it is already linked."""
    row = c.execute("SELECT value FROM settings WHERE key='all'").fetchone()
    d = json.loads(row["value"]) if row else {}
    pages = Settings(facebook=d.get("facebook", [])).model_dump()["facebook"]
    mine = next((x for x in pages if x["page_id"] == page_id), None)
    if mine:
        mine.update(key=token, name=name or mine["name"])
    else:
        pages.append({"page_id": page_id, "name": name, "key": token})
    d["facebook"] = pages
    c.execute("INSERT INTO settings(key,value) VALUES('all',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(d, ensure_ascii=False),))

class _Safe(dict):
    def __missing__(self, k): return ""

def render_md(template, **vals):
    return template.format_map(_Safe(vals))
