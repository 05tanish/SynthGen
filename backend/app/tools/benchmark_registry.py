"""Curated public benchmark dataset registry with SSRF-safe acquisition & caching.

Design & safety guarantees:
- Only explicitly registered, reputable datasets (UCI ML Repository, OpenML)
  with documented licenses and citations are downloadable.
- Arbitrary user-supplied URLs are never fetched (SSRF prevention).
- Redirects to non-allowlisted hosts or private/loopback IP addresses are blocked.
- Strict HTTPS, timeout, retry, max-size, optional SHA-256 checksum verification,
  format/schema validation, and safe path-traversal-proof caching are enforced.
"""

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import hashlib
import io
import ipaddress
import os
from pathlib import Path
import re
import socket
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import pandas as pd
import requests

from app.core.config import settings
from app.core.logging import logger


ALLOWED_BENCHMARK_HOSTS = frozenset({
    "archive.ics.uci.edu",
    "api.openml.org",
    "www.openml.org",
    "openml.org",
    "api.worldbank.org",
})

_SAFE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_MAX_REDIRECTS = 3
_DEFAULT_TIMEOUT_SECONDS = 30
_DEFAULT_RETRIES = 2


@dataclass(frozen=True)
class BenchmarkDatasetSpec:
    benchmark_id: str
    name: str
    source: str
    dataset_identifier: str
    original_url: str
    download_url: str
    file_format: str  # csv | arff
    license: str
    citation: str
    version: str
    description: str
    target_column: Optional[str]
    task_type: Optional[str]  # classification | regression | None
    expected_rows: Optional[int] = None
    expected_columns: Optional[int] = None
    expected_sha256: Optional[str] = None
    csv_has_header: bool = True
    csv_columns: Optional[Tuple[str, ...]] = None
    csv_sep: str = ","
    na_values: Tuple[str, ...] = ("?", "", "NA", "null", "None")
    privacy_notes: str = "Public benchmark dataset; contains no SynthGen user PII."


BENCHMARK_REGISTRY: Dict[str, BenchmarkDatasetSpec] = {
    "uci_iris": BenchmarkDatasetSpec(
        benchmark_id="uci_iris",
        name="UCI Iris",
        source="UCI Machine Learning Repository",
        dataset_identifier="uci:53",
        original_url="https://archive.ics.uci.edu/dataset/53/iris",
        download_url="https://archive.ics.uci.edu/ml/machine-learning-databases/iris/iris.data",
        file_format="csv",
        license="CC BY 4.0",
        citation="Fisher, R. A. (1936). Iris. UCI Machine Learning Repository. https://doi.org/10.24432/C56C76",
        version="1.0",
        description="Classic 3-class botanical classification dataset (4 numeric features, 150 rows).",
        target_column="class",
        task_type="classification",
        expected_rows=150,
        expected_columns=5,
        csv_has_header=False,
        csv_columns=("sepal_length", "sepal_width", "petal_length", "petal_width", "class"),
    ),
    "uci_wine_quality_red": BenchmarkDatasetSpec(
        benchmark_id="uci_wine_quality_red",
        name="UCI Wine Quality (Red)",
        source="UCI Machine Learning Repository",
        dataset_identifier="uci:186",
        original_url="https://archive.ics.uci.edu/dataset/186/wine+quality",
        download_url="https://archive.ics.uci.edu/ml/machine-learning-databases/wine-quality/winequality-red.csv",
        file_format="csv",
        license="CC BY 4.0",
        citation="Cortez, P. et al. (2009). Wine Quality. UCI Machine Learning Repository. https://doi.org/10.24432/C56S3T",
        version="1.0",
        description="Physicochemical properties and sensory quality ratings for red vinho verde wines.",
        target_column="quality",
        task_type="regression",
        expected_rows=1599,
        expected_columns=12,
        csv_has_header=True,
        csv_sep=";",
    ),
    "uci_adult": BenchmarkDatasetSpec(
        benchmark_id="uci_adult",
        name="UCI Adult Census Income",
        source="UCI Machine Learning Repository",
        dataset_identifier="uci:2",
        original_url="https://archive.ics.uci.edu/dataset/2/adult",
        download_url="https://archive.ics.uci.edu/ml/machine-learning-databases/adult/adult.data",
        file_format="csv",
        license="CC BY 4.0",
        citation="Becker, B. & Kohavi, R. (1996). Adult. UCI Machine Learning Repository. https://doi.org/10.24432/C5XW20",
        version="1.0",
        description="Mixed-type demographic census dataset with missing values for binary income classification.",
        target_column="income",
        task_type="classification",
        expected_rows=32561,
        expected_columns=15,
        csv_has_header=False,
        csv_columns=(
            "age", "workclass", "fnlwgt", "education", "education_num",
            "marital_status", "occupation", "relationship", "race", "sex",
            "capital_gain", "capital_loss", "hours_per_week", "native_country", "income",
        ),
        privacy_notes="Historical 1994 US Census extract; standard public ML benchmark.",
    ),
    "openml_diabetes": BenchmarkDatasetSpec(
        benchmark_id="openml_diabetes",
        name="OpenML Pima Indians Diabetes",
        source="OpenML",
        dataset_identifier="openml:37",
        original_url="https://www.openml.org/d/37",
        download_url="https://openml.org/data/v1/download/37/diabetes.arff",
        file_format="arff",
        license="Public",
        citation="OpenML dataset #37 (diabetes). https://www.openml.org/d/37",
        version="1",
        description="Binary classification benchmark for diabetes outcome prediction (8 numeric features).",
        target_column="class",
        task_type="classification",
        expected_rows=768,
        expected_columns=9,
    ),
    "openml_credit_g": BenchmarkDatasetSpec(
        benchmark_id="openml_credit_g",
        name="OpenML German Credit (credit-g)",
        source="OpenML",
        dataset_identifier="openml:31",
        original_url="https://www.openml.org/d/31",
        download_url="https://openml.org/data/v1/download/31/credit-g.arff",
        file_format="arff",
        license="Public",
        citation="OpenML dataset #31 (credit-g). https://www.openml.org/d/31",
        version="1",
        description="Mixed numeric and categorical credit risk classification benchmark (1,000 rows).",
        target_column="class",
        task_type="classification",
        expected_rows=1000,
        expected_columns=21,
    ),
    "uci_car": BenchmarkDatasetSpec(
        benchmark_id="uci_car",
        name="UCI Car Evaluation",
        source="UCI Machine Learning Repository",
        dataset_identifier="uci:19",
        original_url="https://archive.ics.uci.edu/dataset/19/car+evaluation",
        download_url="https://archive.ics.uci.edu/ml/machine-learning-databases/car/car.data",
        file_format="csv",
        license="CC BY 4.0",
        citation="Bohanec, M. (1988). Car Evaluation. UCI Machine Learning Repository. https://doi.org/10.24432/C5JP48",
        version="1.0",
        description="Categorical-only imbalanced multiclass classification dataset (6 categorical features, 1,728 rows).",
        target_column="class",
        task_type="classification",
        expected_rows=1728,
        expected_columns=7,
        csv_has_header=False,
        csv_columns=("buying", "maint", "doors", "persons", "lug_boot", "safety", "class"),
    ),
    "uci_heart_cleveland": BenchmarkDatasetSpec(
        benchmark_id="uci_heart_cleveland",
        name="UCI Heart Disease (Cleveland)",
        source="UCI Machine Learning Repository",
        dataset_identifier="uci:45",
        original_url="https://archive.ics.uci.edu/dataset/45/heart+disease",
        download_url="https://archive.ics.uci.edu/ml/machine-learning-databases/heart-disease/processed.cleveland.data",
        file_format="csv",
        license="CC BY 4.0",
        citation="Janosi, A. et al. (1989). Heart Disease. UCI Machine Learning Repository. https://doi.org/10.24432/C52P4X",
        version="1.0",
        description="Clinical mixed-type dataset containing missing values ('?') for multiclass/binary heart disease evaluation.",
        target_column="num",
        task_type="classification",
        expected_rows=303,
        expected_columns=14,
        csv_has_header=False,
        csv_columns=(
            "age", "sex", "cp", "trestbps", "chol", "fbs", "restecg",
            "thalach", "exang", "oldpeak", "slope", "ca", "thal", "num",
        ),
        privacy_notes="De-identified historical clinical benchmark; public CC BY 4.0.",
    ),
    "worldbank_gdp_per_capita": BenchmarkDatasetSpec(
        benchmark_id="worldbank_gdp_per_capita",
        name="World Bank GDP per Capita (Official API)",
        source="World Bank Open Data",
        dataset_identifier="worldbank:NY.GDP.PCAP.CD",
        original_url="https://data.worldbank.org/indicator/NY.GDP.PCAP.CD",
        download_url="https://api.worldbank.org/v2/country/all/indicator/NY.GDP.PCAP.CD?date=2018:2022&format=json&per_page=2000",
        file_format="worldbank_json",
        license="CC BY 4.0",
        citation="World Bank Open Data. GDP per capita (current US$), indicator NY.GDP.PCAP.CD.",
        version="2018-2022",
        description="Country-year macroeconomic indicator table with natural missingness from the official World Bank v2 API.",
        target_column="value",
        task_type="regression",
        expected_rows=1330,
        expected_columns=6,
        privacy_notes="Aggregate national macroeconomic statistics; no personal data.",
    ),
}


class BenchmarkAcquisitionError(RuntimeError):
    """Raised when a public benchmark cannot be safely downloaded or validated."""


def _cache_dir() -> Path:
    base = Path(settings.FILE_STORAGE_PATH or "./storage").resolve()
    target = (base / "benchmarks").resolve()
    if not str(target).startswith(str(base)):
        raise BenchmarkAcquisitionError("Invalid benchmark cache path configuration.")
    target.mkdir(parents=True, exist_ok=True)
    return target


def _safe_cache_paths(spec: BenchmarkDatasetSpec) -> Tuple[Path, Path]:
    if not _SAFE_ID_PATTERN.match(spec.benchmark_id):
        raise BenchmarkAcquisitionError(f"Unsafe benchmark_id: {spec.benchmark_id!r}")
    safe_ver = re.sub(r"[^a-zA-Z0-9._-]", "_", spec.version)
    cache_root = _cache_dir()
    data_path = (cache_root / f"{spec.benchmark_id}_v{safe_ver}.csv").resolve()
    meta_path = (cache_root / f"{spec.benchmark_id}_v{safe_ver}.meta.json").resolve()
    if not str(data_path).startswith(str(cache_root)) or not str(meta_path).startswith(str(cache_root)):
        raise BenchmarkAcquisitionError("Resolved benchmark cache path escaped cache root.")
    return data_path, meta_path


def _is_public_https_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise BenchmarkAcquisitionError(f"Only HTTPS benchmark URLs are allowed (got {parsed.scheme!r}).")
    hostname = (parsed.hostname or "").lower()
    if hostname not in ALLOWED_BENCHMARK_HOSTS:
        raise BenchmarkAcquisitionError(
            f"Host {hostname!r} is not in the benchmark allowlist ({sorted(ALLOWED_BENCHMARK_HOSTS)})."
        )
    # SSRF defense: refuse literal private/loopback/link-local IPs.
    try:
        ip = ipaddress.ip_address(hostname)
        if not ip.is_global:
            raise BenchmarkAcquisitionError(f"Non-global IP address blocked: {hostname}")
    except ValueError:
        pass


def _verify_resolved_ips_global(hostname: str) -> None:
    try:
        infos = socket.getaddrinfo(hostname, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise BenchmarkAcquisitionError(f"DNS lookup failed for {hostname!r}: {exc}") from exc
    for info in infos:
        addr = info[4][0]
        ip = ipaddress.ip_address(addr)
        if not ip.is_global:
            raise BenchmarkAcquisitionError(f"Benchmark host resolved to non-global IP {addr}; blocked.")


def _fetch_bytes_safely(
    url: str,
    *,
    max_bytes: int,
    timeout: int = _DEFAULT_TIMEOUT_SECONDS,
    retries: int = _DEFAULT_RETRIES,
    session: Optional[Any] = None,
) -> bytes:
    """Fetch HTTPS bytes from allowlisted hosts with redirect checks, retries, and size cap."""
    client = session or requests
    last_error: Optional[Exception] = None

    for attempt in range(retries + 1):
        current_url = url
        try:
            for _ in range(_MAX_REDIRECTS + 1):
                _is_public_https_url(current_url)
                hostname = (urlparse(current_url).hostname or "").lower()
                if session is None:
                    _verify_resolved_ips_global(hostname)
                response = client.get(
                    current_url,
                    timeout=timeout,
                    allow_redirects=False,
                    stream=True,
                )
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                    response.close()
                    if not location:
                        raise BenchmarkAcquisitionError("Redirect response missing Location header.")
                    current_url = location
                    continue
                if response.status_code >= 500:
                    code = response.status_code
                    response.close()
                    raise BenchmarkAcquisitionError(f"Upstream benchmark server returned HTTP {code}.")
                if response.status_code != 200:
                    code = response.status_code
                    response.close()
                    raise BenchmarkAcquisitionError(f"Benchmark download failed with HTTP {code}.")

                chunks: List[bytes] = []
                total = 0
                for chunk in response.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        response.close()
                        raise BenchmarkAcquisitionError(
                            f"Downloaded benchmark exceeds maximum allowed size ({max_bytes} bytes)."
                        )
                    chunks.append(chunk)
                response.close()
                return b"".join(chunks)

            raise BenchmarkAcquisitionError("Exceeded maximum allowed redirects during benchmark download.")
        except BenchmarkAcquisitionError as exc:
            last_error = exc
            msg = str(exc)
            if any(token in msg for token in ("not in the benchmark allowlist", "Only HTTPS", "non-global IP", "exceeds maximum", "HTTP 40")):
                raise
        except Exception as exc:
            last_error = exc
        if attempt < retries:
            time.sleep(0.5 * (2 ** attempt))

    raise BenchmarkAcquisitionError(
        f"Failed to download benchmark dataset after {retries + 1} attempts: {last_error}"
    ) from last_error


def _parse_benchmark_bytes(raw: bytes, spec: BenchmarkDatasetSpec) -> pd.DataFrame:
    import json

    if not raw or not raw.strip():
        raise BenchmarkAcquisitionError("Downloaded benchmark payload is empty.")
    try:
        if spec.file_format == "worldbank_json":
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, list) or len(payload) < 2 or not isinstance(payload[1], list):
                raise ValueError("Unexpected World Bank API JSON envelope.")
            rows = []
            for item in payload[1]:
                if not isinstance(item, dict):
                    continue
                country = item.get("country") or {}
                indicator = item.get("indicator") or {}
                rows.append({
                    "country_code": item.get("countryiso3code") or country.get("id"),
                    "country_name": country.get("value"),
                    "indicator_id": indicator.get("id"),
                    "year": int(item["date"]) if str(item.get("date", "")).isdigit() else None,
                    "value": item.get("value"),
                    "unit": item.get("unit") or "current US$",
                })
            frame = pd.DataFrame(rows)
        elif spec.file_format == "arff":
            from scipy.io import arff as scipy_arff
            records, _meta = scipy_arff.loadarff(io.StringIO(raw.decode("utf-8", errors="replace")))
            frame = pd.DataFrame(records)
            for col in frame.columns:
                if pd.api.types.is_object_dtype(frame[col].dtype):
                    frame[col] = frame[col].map(
                        lambda v: v.decode("utf-8") if isinstance(v, (bytes, bytearray)) else v
                    )
        else:
            frame = pd.read_csv(
                io.BytesIO(raw),
                sep=spec.csv_sep,
                header=0 if spec.csv_has_header else None,
                names=list(spec.csv_columns) if (not spec.csv_has_header and spec.csv_columns) else None,
                na_values=list(spec.na_values),
                skipinitialspace=True,
            )
    except Exception as exc:
        raise BenchmarkAcquisitionError(f"Failed to parse benchmark file: {exc}") from exc

    # Remove trailing empty rows common in UCI .data files.
    frame = frame.dropna(how="all").reset_index(drop=True)
    if frame.empty or len(frame.columns) == 0:
        raise BenchmarkAcquisitionError("Parsed benchmark dataset is empty.")
    if spec.target_column and spec.target_column not in frame.columns:
        raise BenchmarkAcquisitionError(
            f"Expected target column {spec.target_column!r} not found in parsed benchmark columns {list(frame.columns)}."
        )
    return frame


def list_benchmarks() -> List[Dict[str, Any]]:
    """Return catalog metadata for all registered public benchmark datasets."""
    items = []
    for spec in BENCHMARK_REGISTRY.values():
        data_path, _ = _safe_cache_paths(spec)
        entry = asdict(spec)
        entry["cached"] = data_path.exists()
        entry["evaluation_compatible"] = bool(spec.target_column and spec.task_type)
        items.append(entry)
    return items


def get_benchmark_spec(benchmark_id: str) -> BenchmarkDatasetSpec:
    if not isinstance(benchmark_id, str) or not _SAFE_ID_PATTERN.match(benchmark_id):
        raise BenchmarkAcquisitionError(f"Invalid benchmark identifier: {benchmark_id!r}")
    spec = BENCHMARK_REGISTRY.get(benchmark_id)
    if spec is None:
        raise BenchmarkAcquisitionError(f"Unknown benchmark dataset: {benchmark_id!r}")
    return spec


def acquire_benchmark_dataset(
    benchmark_id: str,
    *,
    force_refresh: bool = False,
    max_rows: Optional[int] = 30000,
    session: Optional[Any] = None,
) -> Tuple[pd.DataFrame, bytes, Dict[str, Any]]:
    """Acquire, validate, checksum-verify, and cache a registered benchmark dataset.

    Returns (dataframe, normalized_csv_bytes, provenance_metadata).
    """
    import json

    spec = get_benchmark_spec(benchmark_id)
    data_path, meta_path = _safe_cache_paths(spec)
    max_bytes = int(settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024)

    cache_hit = False
    if not force_refresh and data_path.exists() and meta_path.exists():
        try:
            cached_bytes = data_path.read_bytes()
            cached_meta = json.loads(meta_path.read_text(encoding="utf-8"))
            actual_sha = hashlib.sha256(cached_bytes).hexdigest()
            if actual_sha == cached_meta.get("file_sha256"):
                df = pd.read_csv(io.BytesIO(cached_bytes))
                cache_hit = True
                cached_meta["cache_hit"] = True
                return df, cached_bytes, cached_meta
            logger.warning(f"Benchmark cache checksum mismatch for {benchmark_id}; re-downloading.")
        except Exception as exc:
            logger.warning(f"Failed to read cached benchmark {benchmark_id}: {exc}; re-downloading.")

    raw_bytes = _fetch_bytes_safely(spec.download_url, max_bytes=max_bytes, session=session)
    if spec.expected_sha256:
        raw_sha = hashlib.sha256(raw_bytes).hexdigest()
        if raw_sha.lower() != spec.expected_sha256.lower():
            raise BenchmarkAcquisitionError(
                f"Checksum verification failed for {benchmark_id}: expected {spec.expected_sha256}, got {raw_sha}."
            )

    df = _parse_benchmark_bytes(raw_bytes, spec)
    truncated_for_limit = False
    original_rows = len(df)
    if max_rows is not None and len(df) > max_rows:
        df = df.iloc[:max_rows].reset_index(drop=True)
        truncated_for_limit = True

    csv_bytes = df.to_csv(index=False).encode("utf-8")
    file_sha256 = hashlib.sha256(csv_bytes).hexdigest()
    now_utc = datetime.now(timezone.utc).isoformat()

    meta: Dict[str, Any] = {
        "benchmark_id": spec.benchmark_id,
        "dataset_name": spec.name,
        "benchmark_source": spec.source,
        "dataset_identifier": spec.dataset_identifier,
        "benchmark_url": spec.original_url,
        "download_url": spec.download_url,
        "license": spec.license,
        "citation": spec.citation,
        "benchmark_version": spec.version,
        "description": spec.description,
        "privacy_notes": spec.privacy_notes,
        "download_timestamp": now_utc,
        "file_sha256": file_sha256,
        "raw_download_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "row_count": int(len(df)),
        "original_row_count": int(original_rows),
        "truncated_to_app_limit": truncated_for_limit,
        "column_count": int(len(df.columns)),
        "target_column": spec.target_column,
        "task_type": spec.task_type,
        "origin": "public_benchmark_registry",
        "dataset_role": "benchmark",
        "provenance_declaration": "public_benchmark_registry",
        "authenticity_status": "registered_public_benchmark",
        "cache_hit": cache_hit,
    }

    data_path.write_bytes(csv_bytes)
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    logger.info(f"Cached verified benchmark {benchmark_id} ({len(df)} rows, sha256={file_sha256[:12]})")
    return df, csv_bytes, meta
