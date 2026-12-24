"""GeoJSON service for HUC12 data.

Changelog
---------

- 2026-03-10: Added validation that the `domain` parameter needs to be
  a two character state code.

Example Requests
----------------

Provide the DEP results for a single day over Iowa

https://mesonet-dep.agron.iastate.edu/geojson/huc12.py?\
date=2023-01-01&domain=IA
"""

from datetime import date as dateobj
from typing import Annotated

# needed for Decimal formatting to work
import simplejson as json
from dailyerosion.reference import KG_M2_TO_TON_ACRE, RAMPS
from pydantic import Field
from pyiem.database import get_sqlalchemy_conn, sql_helper
from pyiem.util import logger, utc
from pyiem.webutil import CGIModel, iemapp
from pyiem.web.fields import CALLBACK_FIELD

LOG = logger()


class Schema(CGIModel):
    """See how we are called."""

    callback: CALLBACK_FIELD = None
    date: Annotated[dateobj, Field(description="Date to query")]
    date2: Annotated[
        dateobj | None, Field(description="Optional end date to query")
    ] = None
    domain: Annotated[
        str | None,
        Field(pattern=r"^[A-Z]{2}$", description="Optional domain to query"),
    ] = None


def do(ts, ts2, domain):
    """Do work"""
    utcnow = utc()
    dextra = "valid = :date"
    params = {
        "date": ts,
        "date2": ts2,
        "factor": KG_M2_TO_TON_ACRE,
    }
    if ts2 is not None:
        dextra = "valid >= :date and valid <= :date2"
    domainextra = ""
    if domain is not None:
        domainextra = " and states ~* :state "
        params["state"] = domain
    with get_sqlalchemy_conn("dep") as conn:
        # Get version label
        res = conn.execute(
            sql_helper(
                "SELECT dep_version_label from scenario where scenario_id = 0"
            )
        )
        dep_version_label = ""
        row = res.fetchone()
        if row is not None:
            dep_version_label = row[0]
        res = conn.execute(
            sql_helper(
                """
            WITH data as (
                SELECT ST_asGeoJson(ST_Transform(simple_geom, 4326), 4) as g,
                huc12_id, huc12_code
                from huc12 WHERE scenario_id = 0 {domainextra}),
            obs as (
                SELECT huc12_id,
                sum(coalesce(avg_loss_kgm2, 0)) * :factor as avg_loss,
                sum(coalesce(avg_delivery_kgm2, 0)) * :factor as avg_delivery,
                sum(coalesce(qc_precip_mm, 0)) / 25.4 as qc_precip,
                sum(coalesce(avg_runoff_mm, 0)) / 25.4 as avg_runoff
                from water_results_by_huc12 WHERE {dextra}
                and scenario_id = 0 GROUP by huc12_id)

            SELECT d.g, d.huc12_code,
            coalesce(round(o.avg_loss::numeric, 2), 0),
            coalesce(round(o.qc_precip::numeric, 2), 0),
            coalesce(round(o.avg_delivery::numeric, 2), 0),
            coalesce(round(o.avg_runoff::numeric, 2), 0)
            from data d LEFT JOIN obs o ON (d.huc12_id = o.huc12_id)
        """,
                domainextra=domainextra,
                dextra=dextra,
            ),
            params,
        )
        data = {
            "type": "FeatureCollection",
            "dep_version_label": dep_version_label,
            "date": ts.strftime("%Y-%m-%d"),
            "date2": None if ts2 is None else ts2.strftime("%Y-%m-%d"),
            "features": [],
            "generation_time": utcnow.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "count": res.rowcount,
        }
        avg_loss = []
        qc_precip = []
        avg_delivery = []
        avg_runoff = []
        for row in res:
            avg_loss.append(row[2])
            qc_precip.append(row[3])
            avg_delivery.append(row[4])
            avg_runoff.append(row[5])
            data["features"].append(
                dict(
                    type="Feature",
                    id=row[1],
                    properties=dict(
                        huc_12=row[1],
                        avg_loss=row[2],
                        qc_precip=row[3],
                        avg_delivery=row[4],
                        avg_runoff=row[5],
                    ),
                    geometry=json.loads(row[0]),
                )
            )
    myramp = RAMPS["english"][0]
    if ts2 is not None:
        days = (ts2 - ts).days
        myramp = RAMPS["english"][1]
        if days > 31:
            myramp = RAMPS["english"][2]

    data["jenks"] = dict(
        avg_loss=myramp,
        qc_precip=myramp,
        avg_delivery=myramp,
        avg_runoff=myramp,
    )
    data["max_values"] = dict(
        avg_loss=0 if not avg_loss else max(avg_loss),
        qc_precip=0 if not qc_precip else max(qc_precip),
        avg_delivery=0 if not avg_delivery else max(avg_delivery),
        avg_runoff=0 if not avg_runoff else max(avg_runoff),
    )
    return json.dumps(data)


def get_mckey(environ):
    """Figure out the memcache key"""
    ts = environ["date"]
    ts2 = environ["date2"]
    domain = environ["domain"]
    tkey = "" if ts2 is None else ts2.strftime("%Y%m%d")
    dkey = "" if domain is None else domain
    return f"/geojson/huc12/{ts:%Y%m%d}/{tkey}/{dkey}"


@iemapp(
    content_type="application/geo+json",
    memcachekey=get_mckey,
    help=__doc__,
    schema=Schema,
)
def application(environ, start_response):
    """Do Fun things"""
    domain = environ["domain"]
    ts = environ["date"]
    ts2 = environ["date2"]
    payload = do(ts, ts2, domain)
    start_response("200 OK", [("Content-Type", "application/geo+json")])

    return payload
