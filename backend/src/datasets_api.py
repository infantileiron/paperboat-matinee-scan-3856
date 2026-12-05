import csv

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder

from src.business.profile import PROFILE
from src.csv_input import FIELDS, MAX_BYTES, parse_csv
from src.datasets import list_datasets, read_dataset, save_dataset
from src.security import identity, require_role
from src.storage import engine

router = APIRouter(prefix="/api")


@router.get("/profile")
def model_profile(actor=Depends(identity)):
    return {**PROFILE, "csv_fields": FIELDS}


@router.get("/datasets")
def datasets(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
             actor=Depends(identity)):
    with engine.connect() as conn:
        return list_datasets(conn, limit, offset)


@router.get("/datasets/{dataset_id}/rows")
def dataset_rows(dataset_id: str, actor=Depends(identity)):
    with engine.connect() as conn:
        rows = read_dataset(conn, dataset_id)
    if rows is None:
        raise HTTPException(404, "Dataset not found")
    return {"dataset_id": dataset_id, "rows": rows}


@router.post("/datasets")
async def import_dataset(request: Request, name: str = Header(alias="X-Dataset-Name", min_length=1, max_length=150),
                         actor=Depends(require_role("analyst"))):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
    if content_type != "text/csv":
        raise HTTPException(415, "Upload a UTF-8 text/csv request body")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BYTES:
            raise HTTPException(413, "CSV exceeds 1 MiB")
    return await run_in_threadpool(persist_upload, bytes(raw), name, actor["email"])


def persist_upload(raw, name, email):
    try:
        rows = parse_csv(raw)
    except (ValueError, csv.Error) as error:
        raise HTTPException(422, str(error)) from error
    name = name.strip()
    if not name:
        raise HTTPException(422, "Dataset name is blank")
    with engine.begin() as conn:
        dataset, created = save_dataset(conn, name, rows, email)
    return JSONResponse({"dataset": jsonable_encoder(dataset), "created": created},
                        status_code=201 if created else 200)
