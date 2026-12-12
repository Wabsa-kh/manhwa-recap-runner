"""Write a portable, offline storyboard and continuous chapter reader."""
import csv
import json
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from .render import FPS, _clock
from .pacing import seconds_for_line


def _asset(directory, path):
    path = PurePosixPath(str(path).replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or ":" in str(path):
        raise ValueError("Storyboard art must use a relative path inside the run folder")
    return quote(f"{directory}/{path}", safe="/")


def _rendered(out, beats):
    csv_file, project = out / "video/voiceover.csv", out / "video/recap.mlt"
    if not csv_file.exists() or not project.exists():
        return {}, {}
    with csv_file.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    if [(r["Evidence ID"], r["Voice-over"]) for r in rows] != [(b["id"], b["line"]) for b in beats]:
        return {}, {}
    plates = {}
    for p in ET.parse(project).iterfind("producer"):
        sid = p.findtext("property[@name='shotcut:caption']")
        path = p.findtext("property[@name='recap:plate']") or p.findtext("property[@name='resource']")
        if sid and path and path.startswith("art/") and (out / "video" / path).is_file():
            plates[sid] = _asset("video", path)
    return {r["Evidence ID"]: r for r in rows}, plates


def write_inspector(out, manifest, story, observations):
    out = Path(out)
    if not isinstance(observations, dict):
        observations = {r["id"]: r for r in observations}
    chapters, locations = [], {}
    for c in manifest["chapters"]:
        scenes = []
        for s in c["scenes"]:
            info = observations.get(s["id"], {})
            scenes.append(dict(id=s["id"], image=_asset("ingest", s["image"]),
                               core=s["end"]-s["start"], offset=s["start"]-s["context_start"],
                               height=s["context_end"]-s["context_start"],
                               cue=info.get("cue", ""), uncertain=info.get("uncertain", "")))
            locations[s["id"]] = len(chapters)
        chapters.append(dict(name=c["name"], width=c["width"], height=c["height"], scenes=scenes,
                             scroll=_asset("ingest", c["scroll"]) if c.get("scroll") else "", beats=[]))
    cues, plates = _rendered(out, story["beats"])
    cursor = 0
    for n, b in enumerate(story["beats"], 1):
        sid, line = b["id"], b["line"]
        cue = cues.get(sid, {})
        seconds = float(b.get("seconds", seconds_for_line(line, story.get("wpm", 230))))
        frames = max(3, round(seconds*FPS))
        start, end = cue.get("Start", _clock(cursor)), cue.get("End (exclusive)", _clock(cursor+frames))
        cursor += frames
        if cue:
            pictures = (cue.get("Pictures in reading order") or sid).split(" + ")
        else:
            pictures = [s for s in (sid, b.get("cutaway")) if s]
        beat = dict(number=n, id=sid, line=line, refs=list(dict.fromkeys(b["refs"])),
                    start=start, end=end, pictures=pictures, note=b.get("picture_note", ""),
                    plates=[{"id": s, "image": plates[s]} for s in pictures if s in plates])
        chapters[locations[sid]]["beats"].append(beat)
    data = json.dumps(dict(title=story.get("title") or manifest.get("title") or "Recap",
                           chapters=chapters, rendered=bool(cues)), ensure_ascii=True,
                      separators=(",", ":"))
    # Embedded JSON is text-only data, and source strings enter the DOM through textContent.
    data = data.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    target = out / "storyboard.html"
    target.write_text(_HTML.replace("__STORYBOARD_DATA__", data), encoding="utf-8")
    return target


_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Recap storyboard</title>
<style>
:root{color-scheme:light;--ink:#23212a;--muted:#686672;--line:#dcd8d2;--paper:#faf9f5;--accent:#744467}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.45 "Segoe UI",Arial,sans-serif}
button,select,a{font:inherit}button,select,.file{color:var(--ink);background:transparent;border:1px solid var(--line);border-radius:4px;padding:.35rem .6rem}
button,select,a[href]{cursor:pointer}button:hover,.file:hover,select:hover{background:#eeebe6}button:disabled{opacity:.35;cursor:default}
:focus-visible{outline:2px solid #864180;outline-offset:2px}.file{text-decoration:none;white-space:nowrap}a[hidden],[hidden]{display:none!important}
header{display:flex;align-items:center;justify-content:space-between;gap:1rem;padding:14px clamp(16px,3.2vw,54px);border-bottom:1px solid var(--line)}
h1,h2,p{margin:0}h1{font:600 clamp(19px,2.3vw,30px)/1.12 Georgia,serif}.eyebrow{font:650 11px/1.4 "Segoe UI",sans-serif;letter-spacing:.125em;text-transform:uppercase;color:var(--muted);margin:0 0 3px}
header label,.topbar{display:flex;align-items:center;gap:9px}main{display:grid;grid-template-columns:minmax(0,1.18fr) minmax(370px,.82fr);height:calc(100dvh - var(--header,80px))}
.reader,.script{min-height:0;min-width:0}.reader{display:grid;grid-template-rows:auto 1fr;background:#25232a}
.topbar{min-height:42px;background:#35323a;color:#eee9ef;padding:6px clamp(10px,1.4vw,22px);font-size:12px;flex-wrap:wrap}
.topbar span:first-child{margin-right:auto;font-weight:600}.topbar button,.topbar a{color:inherit;border-color:#64616a;padding:2px 7px;font-size:12px}
.topbar button:hover,.topbar .file:hover{background:#48444f}.rollview{overflow:auto;overscroll-behavior:contain;position:relative;scrollbar-color:#77727b #343139}
.roll{width:min(100%,var(--width));margin-inline:auto}.roll.native{width:var(--width)}
.core{position:relative;overflow:hidden;width:100%;background:white}.core img{display:block;position:absolute;left:0;width:100%;height:auto}
.script{overflow-y:auto;border-left:1px solid var(--line);padding:clamp(16px,2.3vw,32px);scrollbar-gutter:stable}
.navigator{display:flex;gap:5px;align-items:center}.navigator select{width:100%;min-width:0}.navigator button{min-width:35px}
.timing{margin:1.15rem 0 .55rem;color:var(--accent);font:600 12px/1.4 Consolas,monospace}.line{font:clamp(18px,1.9vw,26px)/1.43 Georgia,serif}
h2{font-size:15px;margin:1.3rem 0 .5rem}.note,.cue{color:var(--muted);font-size:13px}.note{margin:.45rem 0}
.proofs{display:grid;gap:1px}.proof{display:block;text-align:left;border:0;border-radius:0;border-top:1px solid var(--line);padding:.48rem 0;width:100%}
.proof strong{font:600 12px/1.4 Consolas,monospace;color:var(--accent);display:block}.proof.active{border-left:3px solid var(--accent);padding-left:.6rem}
.plates{display:flex;gap:8px;flex-wrap:wrap}.plate{display:flex;flex:1 1 140px;min-width:0;flex-direction:column;align-items:flex-start;font:12px Consolas,monospace;background:transparent;border:0;text-align:left;padding:0;color:var(--accent)}
.plate img{display:block;width:100%;height:auto;aspect-ratio:16/9;object-fit:contain;background:#29272d;margin-bottom:4px}
@media(max-width:740px){header{padding:9px 12px;gap:7px}header label{font-size:0;gap:0}header select{font-size:14px}
main{grid-template-columns:1fr;grid-template-rows:minmax(235px,48%) 1fr}.script{border:0;border-top:1px solid var(--line);padding:12px 15px}.topbar{min-height:32px}.line{font-size:18px}.timing{margin:.5rem 0}.plate img{max-height:160px}}
</style></head><body>
<header><div><p class="eyebrow">Recap storyboard</p><h1 id="title"></h1></div><label>Chapter <select id="chapters" aria-label="Chapter"></select></label></header>
<main><section class="reader" aria-label="Continuous source scroll">
<div class="topbar"><span id="position"></span><button id="start" type="button">Chapter start</button><button id="zoom" aria-pressed="false" type="button">Native width</button><a class="file" id="master" download>Save full TIFF</a></div>
<div id="view" class="rollview" tabindex="0" aria-label="Scroll through the chapter"><div id="roll" class="roll"></div></div></section>
<section class="script" aria-label="Narration and source evidence"><div class="navigator">
<button type="button" id="prev" aria-label="Previous beat">&#8592;</button><select id="beats" aria-label="Narration beat"></select><button type="button" id="next" aria-label="Next beat">&#8594;</button></div>
<div id="beat"><p class="timing" id="timing"></p><p class="line" id="line"></p>
<h2>Chosen artwork</h2><div class="plates" id="plates"></div><p class="note" id="note"></p>
<h2>Supporting panels</h2><div class="proofs" id="proofs"></div></div></section></main>
<script id="data" type="application/json">__STORYBOARD_DATA__</script>
<script>
"use strict";
const data=JSON.parse(document.getElementById("data").textContent);
const el=id=>document.getElementById(id);
const make=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n};
const lookup=new Map(data.chapters.flatMap((c,i)=>c.scenes.map(s=>[s.id,{s,i}])));
let chapterIndex=0,beatIndex=0,currentId="",native=false;
const chapter=()=>data.chapters[chapterIndex];
function updateSize(){document.documentElement.style.setProperty("--header",document.querySelector("header").offsetHeight+"px")}
new ResizeObserver(updateSize).observe(document.querySelector("header"));
function seek(id,updateHash=true){
 const found=lookup.get(id);if(!found)return;
 if(found.i!==chapterIndex)openChapter(found.i,false);
 currentId=id;const row=el("scene-"+id),view=el("view");
 view.scrollTop+=row.getBoundingClientRect().top-view.getBoundingClientRect().top;
 el("position").textContent=chapter().name+" / "+id;
 for(const n of el("proofs").children)n.classList.toggle("active",n.dataset.id===id);
 if(updateHash)history.replaceState(null,"","#"+encodeURIComponent(id));
}
function showBeat(i,jump=true){
 const c=chapter(),b=c.beats[i];beatIndex=i;el("beat").hidden=!b;
 el("prev").disabled=i<=0;el("next").disabled=i>=c.beats.length-1;
 if(!b)return;el("beats").value=String(i);
 el("timing").textContent=(data.rendered?"":"Estimated  ")+b.start+" – "+b.end;
 el("line").textContent=b.line;el("note").textContent=b.note;el("plates").replaceChildren();el("proofs").replaceChildren();
 for(const id of b.pictures){
   const src=lookup.get(id);if(!src)continue;
   const plate=b.plates.find(p=>p.id===id);const btn=make("button");btn.className="plate";btn.type="button";
   const im=make("img");im.src=plate?plate.image:src.s.image;im.alt="Chosen artwork for "+id;
   btn.append(im,make("span",id));btn.onclick=()=>seek(id);el("plates").append(btn);
 }
 for(const id of b.refs){
   const src=lookup.get(id);if(!src)continue;const btn=make("button");btn.className="proof";btn.type="button";btn.dataset.id=id;
   btn.append(make("strong",id));const cue=make("div",src.s.cue||"View source panel");cue.className="cue";btn.append(cue);
   if(src.s.uncertain){const note=make("div","Uncertain · "+src.s.uncertain);note.className="note";btn.append(note)}
   btn.onclick=()=>seek(id);el("proofs").append(btn);
 }
 if(jump)seek(b.id);
}
function openChapter(i,jump=true){
 chapterIndex=i;el("chapters").value=String(i);const c=chapter(),roll=el("roll");roll.replaceChildren();
 roll.style.setProperty("--width",c.width+"px");roll.classList.toggle("native",native);
 el("master").hidden=!c.scroll;if(c.scroll)el("master").href=c.scroll;else el("master").removeAttribute("href");
 for(const s of c.scenes){
   const box=make("div"),im=make("img");box.className="core";box.id="scene-"+s.id;box.style.aspectRatio=c.width+"/"+s.core;
   im.loading="lazy";im.decoding="async";im.src=s.image;im.alt=s.id;im.width=c.width;im.height=s.height;
   im.style.top=(-100*s.offset/s.core)+"%";box.append(im);roll.append(box);
 }
 const beats=el("beats");beats.replaceChildren();
 c.beats.forEach((b,k)=>beats.add(new Option("Beat "+b.number+" · "+b.line.slice(0,72),k)));
 if(!c.beats.length){beats.add(new Option("No narration beats",0));beats.disabled=true}else{beats.disabled=false}
 showBeat(0,false);if(jump&&c.scenes.length)seek(c.beats[0]?.id||c.scenes[0].id);
}
document.title=data.title+" · Storyboard";el("title").textContent=data.title;
data.chapters.forEach((c,i)=>el("chapters").add(new Option(c.name,i)));
el("chapters").onchange=e=>openChapter(Number(e.target.value));
el("beats").onchange=e=>showBeat(Number(e.target.value));el("prev").onclick=()=>showBeat(beatIndex-1);
el("next").onclick=()=>showBeat(beatIndex+1);el("start").onclick=()=>seek(chapter().scenes[0].id);
el("zoom").onclick=()=>{native=!native;el("roll").classList.toggle("native",native);el("zoom").setAttribute("aria-pressed",String(native));
el("zoom").textContent=native?"Fit width":"Native width";if(currentId)seek(currentId,false)};
function fromHash(){let id;try{id=decodeURIComponent(location.hash.slice(1))}catch{return false}
 const found=lookup.get(id);if(!found)return false;openChapter(found.i,false);
 const k=chapter().beats.findIndex(b=>b.id===id||b.refs.includes(id));if(k>=0)showBeat(k,false);
 seek(id,false);return true}
if(data.chapters.length&&!fromHash())openChapter(0);window.addEventListener("hashchange",fromHash);
</script></body></html>"""
