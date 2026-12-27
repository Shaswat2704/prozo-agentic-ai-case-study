from fastapi import FastAPI, UploadFile, File, BackgroundTasks, HTTPException
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone
import hashlib, sqlite3, csv, json, logging, threading
import pandas as pd
import base64, os, secrets
from starlette.responses import Response
from contextlib import asynccontextmanager
from .processors import process_one, process_ecr_bundle, safe_cell, InputError

log=logging.getLogger("prozo")
IMAGE_TYPES={".jpg",".jpeg",".png",".webp"}

ROOT=Path(__file__).resolve().parent.parent
UPLOADS=ROOT/"uploads"; OUTPUTS=ROOT/"outputs"; DATA=ROOT/"data"
for p in [UPLOADS/"case1",UPLOADS/"case2",OUTPUTS,DATA]: p.mkdir(parents=True,exist_ok=True)
DB=DATA/"jobs.sqlite3"
@asynccontextmanager
async def lifespan(_app):
    threading.Thread(target=recover_jobs,daemon=True).start()
    yield

app=FastAPI(lifespan=lifespan,title="Prozo Operations Automation",version="2.0.0",description="Local-first parcel extraction and ECR reconciliation")
app.mount("/static",StaticFiles(directory=ROOT/"app"/"static"),name="static")

@app.middleware("http")
async def require_password(request, call_next):
    """Ask for a password when APP_PASSWORD is set (used on the public deployment)."""
    password=os.environ.get("APP_PASSWORD")
    if password and request.url.path!="/api/health":
        try:
            scheme,encoded=request.headers.get("authorization","").split(" ",1)
            given=base64.b64decode(encoded).decode().split(":",1)[1]
        except (ValueError,IndexError):
            scheme,given="",""
        if scheme.lower()!="basic" or not secrets.compare_digest(given.encode(),password.encode()):
            return Response("Password required",401,{"WWW-Authenticate":'Basic realm="Prozo case study"'})
    return await call_next(request)

def connect():
    c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row; c.execute("PRAGMA foreign_keys=ON"); c.execute("PRAGMA journal_mode=WAL"); return c

def init_db():
    with connect() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,case_name TEXT NOT NULL,status TEXT NOT NULL,total INTEGER NOT NULL DEFAULT 0,completed INTEGER NOT NULL DEFAULT 0,failed INTEGER NOT NULL DEFAULT 0,review_required INTEGER NOT NULL DEFAULT 0,message TEXT,output_path TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS job_images(id TEXT PRIMARY KEY,job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,filename TEXT NOT NULL,stored_path TEXT NOT NULL,sha256 TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'PENDING',retry_count INTEGER NOT NULL DEFAULT 0,error_code TEXT,error_message TEXT,extracted_json TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS review_records(id TEXT PRIMARY KEY,job_image_id TEXT NOT NULL UNIQUE REFERENCES job_images(id) ON DELETE CASCADE,reason TEXT NOT NULL,original_json TEXT,corrected_json TEXT,review_status TEXT NOT NULL DEFAULT 'OPEN',reviewer TEXT,reviewed_at TEXT);
        CREATE TABLE IF NOT EXISTS job_events(id INTEGER PRIMARY KEY AUTOINCREMENT,job_id TEXT NOT NULL,event TEXT NOT NULL,details TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        ''')
        schema=c.execute("SELECT sql FROM sqlite_master WHERE name='job_images'").fetchone()[0]
    if "UNIQUE(job_id,sha256)" in schema:
        raise RuntimeError("Old database format. Stop the app, delete data/jobs.sqlite3 (and the -wal and -shm files), then start again.")
init_db()

def event(jid,ev,details=""):
    with connect() as c: c.execute("INSERT INTO job_events(job_id,event,details) VALUES(?,?,?)",(jid,ev,details))
def refresh_counts(jid):
    with connect() as c:
        counts={r["status"]:r["n"] for r in c.execute("SELECT status,count(*) n FROM job_images WHERE job_id=? GROUP BY status",(jid,))}
        done=counts.get("COMPLETED",0)+counts.get("APPROVED",0); failed=counts.get("FAILED",0)+counts.get("REJECTED",0); review=counts.get("REVIEW_REQUIRED",0)
        total=sum(counts.values())
        c.execute("UPDATE jobs SET total=?,completed=?,failed=?,review_required=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",(total,done,failed,review,jid))
        active=counts.get("PROCESSING",0)+counts.get("PENDING",0)
        status="processing" if active else ("completed_with_issues" if failed or review else "completed")
        c.execute("UPDATE jobs SET status=? WHERE id=? AND case_name='case1'",(status,jid))

def run_images(jid, image_ids=None):
    with connect() as c:
        if image_ids:
            rows=c.execute("SELECT * FROM job_images WHERE job_id=? AND id IN (%s)" % ",".join("?"*len(image_ids)),[jid,*image_ids]).fetchall()
        else: rows=c.execute("SELECT * FROM job_images WHERE job_id=? AND status IN ('PENDING','FAILED')",(jid,)).fetchall()
    for row in rows:
        with connect() as c:
            c.execute("UPDATE job_images SET status='PROCESSING',error_code=NULL,error_message=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=?",(row["id"],))
        try:
            result=reuse_result(jid,row) or process_one(row["stored_path"]); status=result["status"]
            with connect() as c:
                c.execute("UPDATE job_images SET status=?,error_code=?,error_message=?,extracted_json=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",(status,result.get("reason_code"),result.get("details"),json.dumps(result),row["id"]))
                if status=="REVIEW_REQUIRED":
                    c.execute("INSERT OR IGNORE INTO review_records(id,job_image_id,reason,original_json) VALUES(?,?,?,?)",(str(uuid4()),row["id"],result.get("reason_code","Manual review"),json.dumps(result)))
            event(jid,"IMAGE_PROCESSED",f"{row['filename']}: {status}")
        except Exception:
            log.exception("Image %s failed",row["id"])
            with connect() as c: c.execute("UPDATE job_images SET status='FAILED',error_code='PROCESSING_EXCEPTION',error_message='This image could not be processed. Try again.',updated_at=CURRENT_TIMESTAMP WHERE id=?",(row["id"],))
            event(jid,"IMAGE_FAILED",row["filename"])
        refresh_counts(jid)
    export_case1(jid)
    refresh_counts(jid)
    with connect() as c: c.execute("UPDATE jobs SET message='Processing finished.' WHERE id=?",(jid,))

def reuse_result(jid,row):
    """Identical files get their own record without running OCR again."""
    with connect() as c:
        first=c.execute("SELECT extracted_json FROM job_images WHERE job_id=? AND sha256=? AND id<>? AND status IN ('COMPLETED','REVIEW_REQUIRED') LIMIT 1",(jid,row["sha256"],row["id"])).fetchone()
    if not first: return None
    result=json.loads(first["extracted_json"])
    result["details"]="Same content as another file in this batch, so its result was reused."
    return result

def recover_jobs():
    """Finish work that a restart interrupted. Assumes a single server process."""
    with connect() as c:
        c.execute("UPDATE job_images SET status='PENDING' WHERE status='PROCESSING'")
        # A forced stop can kill OCR mid-image; give those one automatic retry.
        c.execute("UPDATE job_images SET status='PENDING',retry_count=1 WHERE status='FAILED' AND retry_count=0 AND job_id IN (SELECT id FROM jobs WHERE case_name='case1' AND status='processing')")
        c.execute("UPDATE jobs SET status='failed',message='The server restarted during this check. Please upload the files again.' WHERE case_name='case2' AND status IN ('queued','processing')")
        ids=[r["id"] for r in c.execute("SELECT id FROM jobs WHERE case_name='case1' AND status IN ('queued','processing')")]
    for jid in ids:
        try:
            with connect() as c: pending=[r["id"] for r in c.execute("SELECT id FROM job_images WHERE job_id=? AND status='PENDING'",(jid,))]
            if pending: run_images(jid,pending)
            else: export_case1(jid); refresh_counts(jid)
        except Exception:
            log.exception("Could not resume job %s",jid)

def export_case1(jid):
    with connect() as c: rows=c.execute("SELECT * FROM job_images WHERE job_id=? ORDER BY created_at,id",(jid,)).fetchall()
    out=OUTPUTS/f"shipment_results_{jid}.csv"; fields=["image_file","tracking_awb","weight","dimensions","status","reason_code","confidence","details","retry_count","error_code","error_message"]
    with out.open("w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader()
        for r in rows:
            d=json.loads(r["extracted_json"] or "{}"); corrected=d.get("reviewed_values") or {}; d.update(corrected); d.update(image_file=r["filename"],status=r["status"],retry_count=r["retry_count"],error_code=r["error_code"],error_message=r["error_message"]); w.writerow({k:safe_cell(d.get(k,"")) for k in fields})
    with connect() as c: c.execute("UPDATE jobs SET output_path=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",(str(out),jid))

def run_case2(jid,paths):
    try:
        out=OUTPUTS/f"ecr_compliance_{jid}.xlsx"; meta=process_ecr_bundle(*paths,out)
        with connect() as c: c.execute("UPDATE jobs SET status='completed',completed=1,total=1,message=?,output_path=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",(f"Reconciled {meta['employees']} employees; PF rows parsed {meta['pf_records_parsed']}; ESIC rows parsed {meta['esic_records_parsed']}. {meta['warnings']}",str(out),jid))
    except Exception as exc:
        log.exception("Case 2 job %s failed",jid)
        message=str(exc) if isinstance(exc,InputError) else "The files could not be read. Check that the wagesheet is a valid Excel file and both ECRs are valid PDFs."
        with connect() as c: c.execute("UPDATE jobs SET status='failed',message=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",(message,jid))

def save_upload(f,folder,allowed):
    suffix=Path(f.filename or "").suffix.lower()
    if suffix not in allowed: raise HTTPException(400,f"Unsupported file type for {f.filename}. Allowed: {', '.join(sorted(allowed))}")
    path=folder/f"{uuid4().hex}_{Path(f.filename).stem[:60]}{suffix}"
    h=hashlib.sha256(); size=0
    with path.open("wb") as w:
        while True:
            chunk=f.file.read(1024*1024)
            if not chunk: break
            size+=len(chunk)
            if size>50*1024*1024: path.unlink(missing_ok=True); raise HTTPException(413,f"{f.filename} exceeds 50 MB limit")
            h.update(chunk); w.write(chunk)
    if size==0: path.unlink(missing_ok=True); raise HTTPException(400,f"{f.filename} is empty")
    return path,h.hexdigest()

@app.get("/",response_class=HTMLResponse)
def home(): return FileResponse(ROOT/"app/static/index.html")

@app.post("/api/case1/upload")
def case1(background_tasks:BackgroundTasks,files:list[UploadFile]=File(...)):
    if not files: raise HTTPException(400,"Select at least one JPG, PNG or WEBP image.")
    jid=str(uuid4()); total=len(files); rejected=0
    with connect() as c: c.execute("INSERT INTO jobs(id,case_name,status,total,message) VALUES(?,?,?,?,?)",(jid,"case1","queued",total,"Files are being registered."))
    for f in files:
        name=Path(f.filename or "unnamed").name[:255]
        path,digest,status,error="","","PENDING",None
        try:
            path,digest=save_upload(f,UPLOADS/"case1",IMAGE_TYPES)
        except HTTPException as exc:
            status,error,rejected="REJECTED",exc.detail,rejected+1
        except OSError:
            log.exception("Could not save an upload")
            status,error,rejected="REJECTED","The file could not be saved.",rejected+1
        with connect() as c:
            c.execute("INSERT INTO job_images(id,job_id,filename,stored_path,sha256,status,error_code,error_message) VALUES(?,?,?,?,?,?,?,?)",(str(uuid4()),jid,name,str(path),digest,status,"REJECTED_FILE" if error else None,error))
    with connect() as c: c.execute("UPDATE jobs SET message=? WHERE id=?",(f"Upload saved. {rejected} file(s) rejected." if rejected else "Upload saved. Processing each image.",jid))
    event(jid,"BATCH_UPLOADED",f"{total} files, {rejected} rejected")
    background_tasks.add_task(run_images,jid)
    return {"job_id":jid,"total":total,"message":"Upload accepted. You can leave this page and return using the job ID."}

@app.post("/api/case2/upload")
def case2(background_tasks:BackgroundTasks,wagesheet:UploadFile=File(...),pf_ecr:UploadFile=File(...),esic_ecr:UploadFile=File(...)):
    jid=str(uuid4()); paths=[]
    try:
        for f,ext in [(wagesheet,{".xlsx"}),(pf_ecr,{".pdf"}),(esic_ecr,{".pdf"})]: paths.append(str(save_upload(f,UPLOADS/"case2",ext)[0]))
    except Exception:
        for p in paths: Path(p).unlink(missing_ok=True)
        raise
    with connect() as c: c.execute("INSERT INTO jobs(id,case_name,status,total,message) VALUES(?,?,?,?,?)",(jid,"case2","queued",1,"Documents accepted; reconciliation queued."))
    background_tasks.add_task(run_case2,jid,paths)
    return {"job_id":jid,"total":1,"message":"Documents accepted. Reconciliation is running in the background."}

@app.get("/api/jobs")
def jobs():
    with connect() as c: rows=c.execute("SELECT id,case_name,status,total,completed,failed,review_required,message,created_at,updated_at FROM jobs ORDER BY created_at DESC LIMIT 50").fetchall()
    return [dict(r) for r in rows]

@app.get("/api/jobs/{jid}")
def status(jid:str):
    with connect() as c:
        row=c.execute("SELECT id,case_name,status,total,completed,failed,review_required,message,output_path,created_at,updated_at FROM jobs WHERE id=?",(jid,)).fetchone()
        if not row: raise HTTPException(404,"Job not found")
        d=dict(row)
        if d["case_name"]=="case1": d["images"]=[dict(x) for x in c.execute("SELECT id,filename,status,retry_count,error_code,error_message,extracted_json FROM job_images WHERE job_id=? ORDER BY created_at,id",(jid,))]
    if d.get("output_path"): d["download_url"]=f"/api/jobs/{jid}/download"; d.pop("output_path")
    for x in d.get("images",[]): x["result"]=json.loads(x.pop("extracted_json") or "{}")
    return d

@app.post("/api/jobs/{jid}/retry")
def retry(jid:str,background_tasks:BackgroundTasks):
    with connect() as c:
        job=c.execute("SELECT case_name FROM jobs WHERE id=?",(jid,)).fetchone()
        if not job: raise HTTPException(404,"Job not found")
        if job["case_name"]!="case1": raise HTTPException(400,"Retry is currently supported for parcel-image jobs only.")
        rows=c.execute("SELECT id FROM job_images WHERE job_id=? AND status='FAILED'",(jid,)).fetchall()
        ids=[r["id"] for r in rows]
        if not ids: raise HTTPException(400,"There are no failed images to retry.")
        c.executemany("UPDATE job_images SET status='PENDING',retry_count=retry_count+1 WHERE id=?",[(x,) for x in ids]); c.execute("UPDATE jobs SET status='processing',message='Retrying failed images.' WHERE id=?",(jid,))
    background_tasks.add_task(run_images,jid,ids); event(jid,"RETRY_REQUESTED",f"{len(ids)} failed images"); return {"retrying":len(ids)}

class ReviewBody(BaseModel):
    tracking_awb:str=""; weight:str=""; dimensions:str=""; reviewer:str="operator"
@app.get("/api/jobs/{jid}/reviews")
def reviews(jid:str):
    with connect() as c:
        rows=c.execute("SELECT r.id,r.reason,r.review_status,r.original_json,r.corrected_json,i.filename,i.id image_id FROM review_records r JOIN job_images i ON i.id=r.job_image_id WHERE i.job_id=? ORDER BY r.rowid",(jid,)).fetchall()
    return [{**dict(r),"original":json.loads(r["original_json"] or "{}"),"corrected":json.loads(r["corrected_json"] or "{}") if r["corrected_json"] else None} for r in rows]
@app.post("/api/reviews/{rid}/approve")
def approve(rid:str,body:ReviewBody):
    corrected={"tracking_awb":body.tracking_awb.strip(),"weight":body.weight.strip(),"dimensions":body.dimensions.strip()}
    with connect() as c:
        r=c.execute("SELECT job_image_id FROM review_records WHERE id=?",(rid,)).fetchone()
        if not r: raise HTTPException(404,"Review record not found")
        img=c.execute("SELECT extracted_json,job_id,filename FROM job_images WHERE id=?",(r["job_image_id"],)).fetchone(); original=json.loads(img["extracted_json"] or "{}")
        original["reviewed_values"]=corrected; original["status"]="APPROVED"; original["reviewer"]=body.reviewer
        c.execute("UPDATE job_images SET status='APPROVED',extracted_json=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",(json.dumps(original),r["job_image_id"]))
        c.execute("UPDATE review_records SET corrected_json=?,review_status='APPROVED',reviewer=?,reviewed_at=CURRENT_TIMESTAMP WHERE id=?",(json.dumps(corrected),body.reviewer,rid)); jid=img["job_id"]
    export_case1(jid); refresh_counts(jid); event(jid,"HUMAN_REVIEW_APPROVED",img["filename"]); return {"status":"approved"}

PHOTO_PROBLEMS={"NO_PARCEL","MULTIPLE_PARCELS","PARTIAL_PARCEL","LABEL_BLOCKED"}

class FlagBody(BaseModel):
    flag:str

@app.post("/api/reviews/{rid}/flag")
def flag_photo(rid:str,body:FlagBody):
    """An operator records what is wrong with a photo. No shipment values are kept."""
    if body.flag not in PHOTO_PROBLEMS: raise HTTPException(422,"Choose one of the listed problems.")
    note="Marked by an operator."
    with connect() as c:
        row=c.execute("SELECT i.id,i.job_id,i.filename,i.extracted_json FROM review_records r JOIN job_images i ON i.id=r.job_image_id WHERE r.id=? AND r.review_status='OPEN'",(rid,)).fetchone()
        if not row: raise HTTPException(404,"Review record not found")
        data=json.loads(row["extracted_json"] or "{}")
        data.update(reason_code=body.flag,details=note,tracking_awb="",weight="",dimensions="",confidence=0)
        c.execute("UPDATE job_images SET extracted_json=?,error_code=?,error_message=? WHERE id=?",(json.dumps(data),body.flag,note,row["id"]))
        c.execute("UPDATE review_records SET review_status='FLAGGED',reason=?,reviewed_at=CURRENT_TIMESTAMP WHERE id=?",(body.flag,rid))
    export_case1(row["job_id"]); event(row["job_id"],"PHOTO_FLAGGED",f"{row['filename']}: {body.flag}")
    return {"status":"flagged","flag":body.flag}

@app.get("/api/jobs/{jid}/results")
def results(jid:str):
    """Case 2 verdicts for on-screen viewing, read from the generated workbook."""
    with connect() as c: row=c.execute("SELECT output_path FROM jobs WHERE id=? AND case_name='case2'",(jid,)).fetchone()
    if not row or not row["output_path"] or not Path(row["output_path"]).exists(): raise HTTPException(404,"Results are not ready")
    sheets=pd.read_excel(row["output_path"],sheet_name=["Employee Verification","Summary"],dtype=str)
    records={name:df.fillna("").to_dict("records") for name,df in sheets.items()}
    return {"employees":records["Employee Verification"],"summary":records["Summary"]}

@app.get("/api/jobs/{jid}/download")
def download(jid:str):
    with connect() as c: row=c.execute("SELECT output_path FROM jobs WHERE id=?",(jid,)).fetchone()
    if not row or not row["output_path"] or not Path(row["output_path"]).exists(): raise HTTPException(404,"Output is not ready")
    return FileResponse(row["output_path"],filename=Path(row["output_path"]).name)

@app.get("/api/health")
def health(): return {"status":"ok","database":"sqlite","storage":"local"}
