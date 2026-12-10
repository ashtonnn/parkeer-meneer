from flask import Flask, jsonify, send_from_directory, request, session
from pathlib import Path
import requests, xml.etree.ElementTree as ET
import os, re, time, threading
from datetime import timedelta
import sqlite3
from werkzeug.security import generate_password_hash, check_password_hash
ROOT = Path(__file__).resolve().parent
app = Flask(__name__, static_folder=str(ROOT), static_url_path="")
app.config.update(SECRET_KEY=os.environ.get("SECRET_KEY") or os.urandom(32), SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")), SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=timedelta(days=7))
DB_PATH = Path(os.environ.get("SQLITE_PATH", str(ROOT / "parkeer_meneer.sqlite3")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
def db():
    connection=sqlite3.connect(DB_PATH,timeout=15)
    connection.row_factory=sqlite3.Row
    return connection
with db() as conn:
    conn.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    if "name" not in [row["name"] for row in conn.execute("PRAGMA table_info(users)")]:
        conn.execute("ALTER TABLE users ADD COLUMN name TEXT NOT NULL DEFAULT ''")

@app.post("/api/auth/register")
def register():
    data=request.get_json(silent=True) or {}
    email=str(data.get("email","")).strip().lower()
    password=str(data.get("password",""))
    name=str(data.get("name","")).strip()[:80]
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+",email) or len(email)>255 or not 12<=len(password)<=128:
        return jsonify(error="Gebruik een geldig e-mailadres en een wachtwoord van 12–128 tekens"),400
    try:
        with db() as conn:
            result=conn.execute("INSERT INTO users (email,password_hash,name) VALUES (?,?,?)",(email,generate_password_hash(password),name))
            uid=result.lastrowid
    except sqlite3.IntegrityError:
        return jsonify(error="Registreren mislukt; e-mailadres mogelijk al in gebruik"),409
    session.clear();session.permanent=True;session["uid"]=uid
    return jsonify(email=email),201

@app.post("/api/auth/login")
def login():
    data=request.get_json(silent=True) or {}
    email=str(data.get("email","")).strip().lower()
    with db() as conn:
        user=conn.execute("SELECT id,email,password_hash FROM users WHERE email=?",(email,)).fetchone()
    if not user or not check_password_hash(user["password_hash"],str(data.get("password",""))):
        return jsonify(error="E-mailadres of wachtwoord onjuist"),401
    session.clear();session.permanent=True;session["uid"]=user["id"]
    return jsonify(email=user["email"])

@app.post("/api/auth/logout")
def logout():
    session.clear();return jsonify(ok=True)

@app.get("/api/auth/me")
def me():
    uid=session.get("uid")
    if not uid:return jsonify(configured=True,email=None)
    with db() as conn:
        user=conn.execute("SELECT email,name FROM users WHERE id=?",(uid,)).fetchone()
    return jsonify(configured=True,email=user["email"] if user else None,name=user["name"] if user else None,admin=bool(user and os.environ.get("ADMIN_EMAIL") and user["email"]==os.environ["ADMIN_EMAIL"].strip().lower()))

@app.post("/api/auth/profile")
def profile():
    uid=session.get("uid")
    if not uid:return jsonify(error="Niet ingelogd"),401
    data=request.get_json(silent=True) or {}
    email=str(data.get("email","")).strip().lower()
    name=str(data.get("name","")).strip()
    password=str(data.get("current_password",""))
    new=str(data.get("new_password",""))
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+",email) or len(email)>255 or len(name)>80 or (new and not 12<=len(new)<=128):
        return jsonify(error="Controleer e-mail, naam en wachtwoord (minimaal 12 tekens)"),400
    with db() as conn:
        user=conn.execute("SELECT password_hash FROM users WHERE id=?",(uid,)).fetchone()
        if not user or not check_password_hash(user["password_hash"],password):
            return jsonify(error="Huidig wachtwoord onjuist"),403
        try:
            if new:
                conn.execute("UPDATE users SET email=?,name=?,password_hash=? WHERE id=?",(email,name,generate_password_hash(new),uid))
            else:
                conn.execute("UPDATE users SET email=?,name=? WHERE id=?",(email,name,uid))
        except sqlite3.IntegrityError:
            return jsonify(error="E-mailadres al in gebruik"),409
    return jsonify(email=email,name=name)

@app.get("/admin")
def admin_page():
    uid=session.get("uid")
    if not uid:return "Geen toegang",403
    with db() as conn:
        user=conn.execute("SELECT email FROM users WHERE id=?",(uid,)).fetchone()
    if not user or not os.environ.get("ADMIN_EMAIL") or user["email"]!=os.environ["ADMIN_EMAIL"].strip().lower():
        return "Geen toegang",403
    return send_from_directory(ROOT,"admin.html")

def is_admin():
    uid=session.get("uid")
    admin_email=os.environ.get("ADMIN_EMAIL","").strip().lower()
    if not uid or not admin_email:return False
    with db() as conn:
        user=conn.execute("SELECT email FROM users WHERE id=?",(uid,)).fetchone()
    return bool(user and user["email"]==admin_email)

@app.patch("/api/admin/users/<int:user_id>")
def admin_update_user(user_id):
    if not is_admin():return jsonify(error="Geen toegang"),403
    data=request.get_json(silent=True) or {}
    name=str(data.get("name","")).strip()
    email=str(data.get("email","")).strip().lower()
    if len(name)>80 or len(email)>255 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+",email):
        return jsonify(error="Ongeldige naam of e-mailadres"),400
    admin_email=os.environ.get("ADMIN_EMAIL","").strip().lower()
    with db() as conn:
        user=conn.execute("SELECT email FROM users WHERE id=?",(user_id,)).fetchone()
        if not user:return jsonify(error="Gebruiker niet gevonden"),404
        if user["email"]==admin_email and email!=admin_email:
            return jsonify(error="Beheerderadres kan niet via deze pagina worden gewijzigd"),400
        if user["email"]!=admin_email and email==admin_email:
            return jsonify(error="Beheerderadres is gereserveerd"),400
        try:
            conn.execute("UPDATE users SET name=?,email=? WHERE id=?",(name,email,user_id))
        except sqlite3.IntegrityError:
            return jsonify(error="E-mailadres is al in gebruik"),409
    return jsonify(ok=True)

@app.delete("/api/admin/users/<int:user_id>")
def admin_delete_user(user_id):
    if not is_admin():return jsonify(error="Geen toegang"),403
    if user_id==session.get("uid"):
        return jsonify(error="Je kunt je eigen beheerdersaccount hier niet verwijderen"),400
    with db() as conn:
        user=conn.execute("SELECT email FROM users WHERE id=?",(user_id,)).fetchone()
        if not user:return jsonify(error="Gebruiker niet gevonden"),404
        if user["email"]==os.environ.get("ADMIN_EMAIL","").strip().lower():
            return jsonify(error="Beheerdersaccount kan niet worden verwijderd"),400
        conn.execute("DELETE FROM users WHERE id=?",(user_id,))
    return jsonify(ok=True)

@app.get("/api/admin/users")
def admin_users():
    admin_email=os.environ.get("ADMIN_EMAIL","").strip().lower()
    if not admin_email or not session.get("uid"):
        return jsonify(error="Geen toegang"),403
    with db() as conn:
        admin=conn.execute("SELECT email FROM users WHERE id=?",(session["uid"],)).fetchone()
        if not admin or admin["email"]!=admin_email:
            return jsonify(error="Geen toegang"),403
        users=[dict(row) for row in conn.execute("SELECT id,email,name,created_at FROM users ORDER BY id DESC LIMIT 500")]
    for user in users:
        user["is_admin"]=user["email"]==admin_email
    return jsonify(users=users,count=len(users))

WFS = os.environ.get("ROTTERDAM_PARKING_WFS", "https://diensten.rotterdam.nl/arcgis/services/SB_Infra/Parkeervoorzieningen/MapServer/WFSServer")
HEADERS = {"User-Agent": "ParkeerMeneer/0.4 educational prototype"}
_parking_cache = {"expires": 0, "payload": None}
_parking_lock = threading.Lock()

def _parking_position(geometry):
    """Get representative lon/lat for Point, MultiPoint, LineString or Polygon GeoJSON."""
    if not isinstance(geometry, dict): return None
    kind, coords = geometry.get("type"), geometry.get("coordinates")
    if kind == "Point" and isinstance(coords, list) and len(coords) >= 2: return coords[:2]
    if kind == "MultiPoint" and coords: return coords[0][:2]
    if kind == "LineString" and coords: return coords[len(coords)//2][:2]
    if kind == "MultiLineString" and coords and coords[0]: return coords[0][len(coords[0])//2][:2]
    if kind == "Polygon" and coords and coords[0]:
        ring=coords[0];return [sum(p[0] for p in ring)/len(ring),sum(p[1] for p in ring)/len(ring)]
    if kind == "MultiPolygon" and coords and coords[0] and coords[0][0]:
        ring=coords[0][0];return [sum(p[0] for p in ring)/len(ring),sum(p[1] for p in ring)/len(ring)]
    return None

@app.get("/")
def home():
    return send_from_directory(ROOT, "index.html")

# Datasetkeuze op basis van de door school aangeleverde Cityverse JSON-LD-metadata.
# Catalogusmetadata is geen bewijs dat een externe dienst bereikbaar is.
@app.get("/api/school/data-sources")
def school_data_sources():
    return jsonify(
        project="Cityverse / Parkeer Meneer",
        strategy="Echte Rotterdamse geografische objecten waar beschikbaar; bezetting altijd expliciet gesimuleerd",
        sources=[
            {"id":"rotterdam-bor-2d","title":"Rotterdam Beheer Openbare Ruimte 2D",
             "school_metadata":"689f8244faa203e6255bc0dc.jsonld",
             "selected":True,"role":"Geografische parkeervoorzieningen",
             "service_url":WFS,"app_endpoint":"/api/parking",
             "availability":"runtime_check_required","live_occupancy":False},
            {"id":"bgt-wegdeel","title":"BGT wegdeel / Rotterdam openbare ruimte 3D",
             "school_metadata":"65ef253efe2ac522c6ac7b67.jsonld",
             "selected":True,"role":"Aanvullende geografische context, niet zichtbaar als technische kaartlaag",
             "service_url":_BGT_ITEMS,"app_endpoint":"/api/school/bgt?lat=51.9228&lon=4.4852",
             "availability":"runtime_check_required","live_occupancy":False},
            {"id":"rotterdam-3d","title":"Rotterdam 3D openbare ruimte",
             "school_metadata":"65ef253efe2ac522c6ac7b67.jsonld",
             "selected":False,"role":"Buiten scope van het 2D parkeerprototype","live_occupancy":False},
            {"id":"shadow-2025","title":"Rotterdam 3D schaduwanalyse 2025",
             "school_metadata":"6a9e88a6c1a440ac478cb37b.jsonld",
             "selected":False,"role":"Niet relevant voor parkeerbezetting","live_occupancy":False}
        ],
        occupancy={"mode":"synthetic","sensor_count_per_street":24,
                   "interval_minutes":15,"measurements_per_street_per_day":2304,
                   "real_sensor_feed_connected":False},
        caveat="Gemeentelijke parkeerobjecten zijn geen live sensormetingen; controleer /api/parking voor werkelijk ontvangen objecten."
    )

@app.get("/api/health")
def health():
    return jsonify(status="ok", geographic_source="Rotterdam parking WFS (best effort)", occupancy="synthetic")

# School-provided Cityverse/Open Urban Platform API references (IoT en API data Brian).
# This endpoint retrieves catalog metadata, not live parking occupancy or 3D geometry.
_cityverse_cache={"expires":0.0,"payload":None}
_cityverse_lock=threading.Lock()

@app.get("/api/cityverse/catalog")
def cityverse_catalog():
    now=time.monotonic()
    with _cityverse_lock:
        if _cityverse_cache["payload"] is not None and now < _cityverse_cache["expires"]:
            return jsonify(_cityverse_cache["payload"])
    endpoints={
        "hubs":"https://hub.clearly.app/api/hubs",
        "datasets":"https://hub.clearly.app/api/datasets",
    }
    results={}
    for kind,url in endpoints.items():
        try:
            response=requests.get(url,headers={"Accept":"application/json"},timeout=6)
            response.raise_for_status()
            data=response.json()
            if isinstance(data,list):
                items=data
            elif isinstance(data,dict):
                items=next((data[k] for k in ("items","results","data") if isinstance(data.get(k),list)),[])
            else:
                items=[]
            # Bounded, metadata-only sample; do not expose arbitrary source fields.
            sample=[]
            for item in items[:30]:
                if not isinstance(item,dict):continue
                sample.append({"id":str(item.get("id",""))[:100],"name":str(item.get("name") or item.get("title") or "")[:160]})
            results[kind]={"status":"connected","count_returned":len(items),"sample":sample,"url":url}
        except (requests.RequestException,ValueError,TypeError) as exc:
            results[kind]={"status":"unavailable","error":str(exc)[:160],"url":url}
    payload={"source_document":"IoT en API data Brian (school)","type":"catalog_metadata","occupancy":"synthetic_not_from_cityverse","three_d_geometry":"not_integrated","sources":results}
    with _cityverse_lock:
        _cityverse_cache.update(expires=time.monotonic()+300,payload=payload)
    return jsonify(payload)

@app.get("/api/cityverse/rotterdam-3d")
def cityverse_rotterdam_3d():
    """Inspect school-supplied OUP catalog for Rotterdam 3D resources; no geometry claims."""
    endpoint="https://hub.clearly.app/api/datasets"
    try:
        response=requests.get(endpoint,params={"search":"3D Rotterdam"},headers={"Accept":"application/json"},timeout=12)
        response.raise_for_status()
        data=response.json()
        if isinstance(data,list):
            items=data
        elif isinstance(data,dict):
            items=next((data[k] for k in ("items","results","data") if isinstance(data.get(k),list)),[])
        else:
            items=[]
        matches=[]
        for item in items[:1000]:
            if not isinstance(item,dict):continue
            name=str(item.get("name") or item.get("title") or "")
            if "rotterdam" not in name.lower() or "3d" not in name.lower():continue
            # Return catalog references only, never claim URLs are validated 3D tiles.
            references=[]
            def scan(obj,depth=0):
                if depth>3 or len(references)>=25:return
                if isinstance(obj,dict):
                    for k,v in obj.items():
                        if isinstance(v,str) and v.startswith(("https://","http://")) and any(t in k.lower() for t in ("url","uri","href","endpoint","download")):
                            references.append({"field":str(k)[:60],"url":v[:600]})
                        elif isinstance(v,(dict,list)):scan(v,depth+1)
                elif isinstance(obj,list):
                    for v in obj[:30]:scan(v,depth+1)
            scan(item)
            matches.append({"name":name[:180],"id":str(item.get("id") or item.get("_id") or "")[:120],"references":references})
            if len(matches)>=20:break
        return jsonify(status="connected",source="School OUP / Clearly.Hub",query="3D Rotterdam",count_returned=len(items),matches=matches,geometry_loaded=False,notes="Catalog references only; 3D tile URLs still need validation")
    except (requests.RequestException,ValueError,TypeError) as exc:
        return jsonify(status="unavailable",source="School OUP / Clearly.Hub",error=str(exc)[:180],geometry_loaded=False),503

@app.get("/api/cityverse/tiles-check")
def cityverse_tiles_check():
    """Inspect official Rotterdam 3D Tiles manifests; no claim of rendered geometry."""
    sources=[
        ("Rotterdam 3D textured buildings LoD2 (municipality)",
         "https://www.3drotterdam.nl/datasource-data/a6aee273-9406-41c4-a504-de2a59f7d514/tileset.json"),
        ("3D Tiles Nederland Rotterdam BAG",
         "https://3dtilesnederland.nl/tiles/1.0/implicit/nederland/599.json"),
    ]
    results=[]
    for name,url in sources:
        try:
            response=requests.get(url,headers={"Accept":"application/json"},timeout=12)
            response.raise_for_status()
            if len(response.content)>2000000:raise ValueError("Manifest te groot")
            data=response.json()
            root=data.get("root") if isinstance(data,dict) else None
            asset=data.get("asset") if isinstance(data,dict) else None
            valid=isinstance(root,dict) and isinstance(asset,dict) and bool(root.get("boundingVolume"))
            results.append({"source":name,"url":url,"status":"verified" if valid else "invalid_manifest",
                            "tileset_version":str(asset.get("version",""))[:40] if isinstance(asset,dict) else "",
                            "root_bounding_volume":bool(root.get("boundingVolume")) if isinstance(root,dict) else False})
        except (requests.RequestException,ValueError,TypeError) as exc:
            results.append({"source":name,"url":url,"status":"unavailable","error":str(exc)[:160]})
    return jsonify(status="verified" if any(s["status"]=="verified" for s in results) else "unavailable",
                   sources=results,school_catalog="OUP API connected separately; 3D geometry from official Rotterdam providers",
                   geometry_loaded_in_app=False,viewer_path="/rotterdam-tiles-viewer.html")

@app.get("/api/parking")
def parking():
    now=time.monotonic()
    with _parking_lock:
        if _parking_cache["payload"] is not None and now < _parking_cache["expires"]:
            return jsonify(_parking_cache["payload"])
    try:
        response=requests.get(WFS,params={"service":"WFS","request":"GetCapabilities","version":"2.0.0"},headers=HEADERS,timeout=8)
        response.raise_for_status()
        root=ET.fromstring(response.content)
        types=[el.text for ft in root.findall(".//{*}FeatureType") for el in [ft.find("{*}Name")] if el is not None and el.text]
        if not types: raise ValueError("Geen WFS-featuretypes gevonden")
        features=[]; seen=set()
        for typename in types[:6]:
            if len(features)>=300:break
            params={"service":"WFS","version":"2.0.0","request":"GetFeature","typeNames":typename,"count":250,"outputFormat":"application/json","srsName":"EPSG:4326"}
            try:
                res=requests.get(WFS,params=params,headers=HEADERS,timeout=9)
                if not res.ok or "json" not in res.headers.get("content-type","").lower():continue
                data=res.json()
            except (requests.RequestException,ValueError):continue
            for feature in data.get("features",[]):
                position=_parking_position(feature.get("geometry"))
                if position is None:continue
                if not isinstance(feature.get("properties"),dict):continue
                try:lon,lat=map(float,position)
                except (ValueError,TypeError):continue
                if not (51.7<lat<52.2 and 3.7<lon<4.9):continue
                # Filter on the actual Rotterdam municipality extent; never expose
                # out-of-range or malformed coordinates as verified parking locations.
                if not (-180 <= lon <= 180 and -90 <= lat <= 90):continue
                props=feature.get("properties") or {}
                name=next((str(v) for k,v in props.items() if any(t in k.lower() for t in ("naam","name","straat","type")) and v is not None),"Parkeervoorziening")
                key=(round(lat,6),round(lon,6),typename)
                if key in seen:continue
                seen.add(key)
                features.append({"id":str(feature.get("id") or len(features))[:100],"name":name[:80],"lat":lat,"lon":lon,"source":"Rotterdam WFS","layer":typename[:100]})
                if len(features)>=300:break
        if not features:raise ValueError("Geen bruikbare geografische objecten ontvangen")
        payload={"mode":"live","features":features,"feature_count":len(features),"types":types,
                 "occupancy":"not_available","source":"Rotterdam parking WFS",
                 "source_url":WFS,"data_kind":"official_parking_objects",
                 "sample_limited":True,"note":"Echte gemeentelijke objectlocaties; geen live vrij/bezetmetingen."}
        ttl=900
    except (requests.RequestException,ValueError,ET.ParseError) as exc:
        app.logger.warning("WFS parking: %s",exc)
        payload={"mode":"unavailable","features":[],"feature_count":0,
                 "message":str(exc)[:180],"occupancy":"not_available",
                 "source":"Rotterdam parking WFS","source_url":WFS,
                 "data_kind":"official_parking_objects",
                 "note":"Externe bron onbereikbaar; geen gemeentelijke objectlocaties bevestigd."}
        ttl=120
    with _parking_lock:
        _parking_cache.update(expires=time.monotonic()+ttl,payload=payload)
    return jsonify(payload)

@app.get("/api/nearby-garages")
def nearby_garages():
    try:
        lat=float(request.args.get("lat",""))
        lon=float(request.args.get("lon",""))
        if not (51.7<lat<52.2 and 3.7<lon<4.9):
            return jsonify(error="Locatie buiten Rotterdam"),400
    except (ValueError,TypeError):
        return jsonify(error="Ongeldige coördinaten"),400
    query=f'[out:json][timeout:12];(nwr["amenity"="parking"]["parking"="multi-storey"](around:2500,{lat},{lon});nwr["amenity"="parking"]["parking"="underground"](around:2500,{lat},{lon});nwr["amenity"="parking"]["parking"="surface"]["name"](around:2500,{lat},{lon});nwr["amenity"="parking"]["name"](around:2500,{lat},{lon}););out center 150;'
    for url in ("https://overpass-api.de/api/interpreter","https://overpass.private.coffee/api/interpreter","https://overpass.kumi.systems/api/interpreter"):
        try:
            res=requests.get(url,params={"data":query},headers=HEADERS,timeout=7)
            res.raise_for_status()
            return jsonify(elements=res.json().get("elements",[]))
        except (requests.RequestException,ValueError) as exc:
            app.logger.warning("OSM garage endpoint %s: %s",url,exc)
            continue
    # Independent official Dutch parking register fallback.
    try:
        rdw=requests.get("https://opendata.rdw.nl/resource/8mwp-wd9d.json",params={"$limit":5000},headers=HEADERS,timeout=8)
        rdw.raise_for_status()
        elements=[]
        for row in rdw.json():
            point=row.get("location") or row.get("geolocation") or {}
            try:
                y=float(point.get("latitude") or row.get("latitude")); x=float(point.get("longitude") or row.get("longitude"))
            except (ValueError,TypeError,AttributeError):
                continue
            if ((y-lat)*111)**2+((x-lon)*69)**2>4.5**2: continue
            name=row.get("areadesc") or row.get("area_desc") or row.get("name")
            if not name: continue
            elements.append({"lat":y,"lon":x,"tags":{"name":name,"source":"RDW"}})
        if elements:
            return jsonify(elements=elements,source="RDW")
    except (requests.RequestException,ValueError,TypeError) as exc:
        app.logger.warning("RDW fallback: %s",exc)
    return jsonify(error="Kaartdienst tijdelijk niet bereikbaar",elements=[]),503


# School-provided BGT/PDOK source: actual road-area features, NEVER live parking sensors.
# Link to source metadata: https://api.pdok.nl/kadaster/bgt/ogc/v1/collections/wegdeel
_BGT_ITEMS="https://api.pdok.nl/kadaster/bgt/ogc/v1/collections/wegdeel/items"
_bgt_cache={}
_bgt_lock=threading.Lock()

@app.get("/api/school/bgt")
def school_bgt():
    """Read and summarize actual BGT road polygons near a selected Rotterdam street."""
    try:
        lat=float(request.args.get("lat",""))
        lon=float(request.args.get("lon",""))
        if not (51.80 <= lat <= 52.05 and 4.20 <= lon <= 4.70):
            return jsonify(error="Kies een locatie binnen Rotterdam"),400
    except (TypeError, ValueError):
        return jsonify(error="Ongeldige coördinaten"),400
    # Small bbox limits work and response size; numbers represent WGS84 longitude/latitude.
    import math
    try:
        radius=float(request.args.get("radius",150))
        if not math.isfinite(radius) or not 25 <= radius <= 2000: raise ValueError()
    except (ValueError,TypeError):
        return jsonify(error="Radius moet tussen 25 en 2000 meter liggen"),400
    dy=radius/111320
    dx=dy/math.cos(math.radians(lat))
    box=[round(lon-dx,6),round(lat-dy,6),round(lon+dx,6),round(lat+dy,6)]
    key=(round(lat,4),round(lon,4),radius)
    now=time.monotonic()
    with _bgt_lock:
        entry=_bgt_cache.get(key)
        if entry and entry["expires"]>now:
            return jsonify(entry["payload"])
    source="PDOK BGT OGC API Features / wegdeel"
    try:
        response=requests.get(_BGT_ITEMS,params={
            "bbox":",".join(str(v) for v in box),"limit":150,"f":"json"
        },headers={"Accept":"application/geo+json","User-Agent":"ParkeerMeneer-Educational-Prototype/1.0"},timeout=14)
        response.raise_for_status()
        if len(response.content)>6500000:
            raise ValueError("BGT-antwoord te groot")
        data=response.json()
        if isinstance(data,dict) and isinstance(data.get("features"),list):
            from urllib.parse import urljoin, urlparse
            page=data
            for _ in range(9):
                nxt=next((x.get("href") for x in page.get("links",[]) if x.get("rel")=="next"),None)
                if not nxt: break
                url=urljoin(response.url,nxt)
                if urlparse(url).netloc!=urlparse(_BGT_ITEMS).netloc: break
                try:
                    rr=requests.get(url,headers={"Accept":"application/geo+json"},timeout=4)
                    rr.raise_for_status()
                    page=rr.json()
                    data["features"].extend(page.get("features",[]))
                except (requests.RequestException,ValueError,TypeError) as exc:
                    app.logger.warning("BGT partial pagination: %s",exc)
                    break
        if not isinstance(data,dict) or not isinstance(data.get("features"),list):
            raise ValueError("Geen GeoJSON FeatureCollection ontvangen")
        features=[]
        sample_count=0
        parking_surfaces=0
        for item in data["features"]:
            if not isinstance(item,dict):
                continue
            geo=item.get("geometry") or {}
            if geo.get("type") not in ("Polygon","MultiPolygon") or not geo.get("coordinates"):
                continue
            props=item.get("properties") or {}
            if not isinstance(props,dict):
                props={}
            sample_count+=1
            # 'parkeervlak' is a BGT Wegdeel function, not an available parking bay.
            function=next((str(value) for field,value in props.items()
                          if ("functie" in field.lower() or "function" in field.lower())
                          and isinstance(value,str)), "Onbekend")
            if "parkeer" in function.lower():
                parking_surfaces+=1
            if "parkeer" in function.lower():
                features.append({"type":"Feature","id":str(item.get("id",""))[:120],
                                 "properties":{"functie":function[:100]},
                                 "geometry":geo})
        payload={"status":"connected","source":source,
                 "source_url":_BGT_ITEMS,"type":"official_geographic_road_areas",
                 "location":{"lat":lat,"lon":lon},"bbox":box,
                 "sample_count":sample_count,"parking_surface_count":parking_surfaces,
                 "sample_limited":True,"features":{"type":"FeatureCollection","features":features},
                 "occupancy":"synthetic_not_from_bgt",
                 "note":"BGT-wegdelen zijn echt; de gekleurde parkeerbezetting is een afzonderlijke simulatie."}
        ttl=900
    except (requests.RequestException,ValueError,TypeError) as exc:
        payload={"status":"unavailable","source":source,"source_url":_BGT_ITEMS,
                 "type":"official_geographic_road_areas","sample_count":0,
                 "parking_surface_count":0,"features":{"type":"FeatureCollection","features":[]},
                 "occupancy":"synthetic_not_from_bgt","error":str(exc)[:180]}
        ttl=90
    with _bgt_lock:
        _bgt_cache[key]={"expires":now+ttl,"payload":payload}
        if len(_bgt_cache)>30:
            _bgt_cache.clear()
    return jsonify(payload)


# Exact-name OSM road ways, not the limited Nominatim search result list.
_street_geometry_cache={}
_street_geometry_lock=threading.Lock()

@app.get("/api/street-geometry")
def street_geometry():
    import json
    import math
    name=request.args.get("name","").strip()
    try:
        lat=float(request.args.get("lat",""))
        lon=float(request.args.get("lon",""))
        if not (51.80 <= lat <= 52.05 and 4.20 <= lon <= 4.70):
            raise ValueError()
    except (ValueError,TypeError):
        return jsonify(error="Ongeldige Rotterdamse locatie"),400
    if not name or len(name)>120 or any(ord(c)<32 for c in name):
        return jsonify(error="Ongeldige straatnaam"),400
    key=(name.casefold(),round(lat,2),round(lon,2))
    now=time.monotonic()
    with _street_geometry_lock:
        cached=_street_geometry_cache.get(key)
        if cached and cached[0]>now:
            return jsonify(cached[1])
    # Exact name, bounded around the geocoded street. JSON escaping prevents query injection.
    query='[out:json][timeout:7];way["highway"]["name"='+json.dumps(name,ensure_ascii=False)+'](around:5000,'+str(lat)+','+str(lon)+');out geom;'
    try:
        response=None
        for endpoint in ("https://overpass-api.de/api/interpreter","https://overpass.private.coffee/api/interpreter","https://overpass.kumi.systems/api/interpreter"):
            try:
                candidate=requests.get(endpoint,params={"data":query},headers=HEADERS,timeout=(3,6))
                candidate.raise_for_status()
                if candidate.json().get("remark"): continue
                response=candidate
                break
            except (requests.RequestException,ValueError):
                continue
        if response is None:
            raise ValueError("Alle Overpass-bronnen onbereikbaar")
        if len(response.content)>2500000:
            raise ValueError("Straatgeometrie te groot")
        data=response.json()
        if data.get("remark"):
            raise ValueError("Onvolledig Overpass-antwoord")
        ways=[]
        for item in data.get("elements",[]):
            if item.get("type")!="way":
                continue
            tags=item.get("tags",{})
            if tags.get("name","").casefold()!=name.casefold():
                continue
            points=[[p["lon"],p["lat"]] for p in item.get("geometry",[]) if isinstance(p.get("lon"),(int,float)) and isinstance(p.get("lat"),(int,float)) and math.isfinite(p["lon"]) and math.isfinite(p["lat"])]
            if len(points)>=2:
                ways.append((tags.get("highway",""),{"type":"LineString","coordinates":points}))
        main_types={"motorway","trunk","primary","secondary","tertiary","unclassified","residential","living_street","pedestrian"}
        main=[g for kind,g in ways if kind in main_types]
        geometries=main or [g for kind,g in ways]
        payload={"status":"available" if geometries else "not_found","source":"OpenStreetMap / Overpass","geometries":geometries}
        ttl=3600 if geometries else 120
    except (requests.RequestException,ValueError,TypeError,AttributeError,KeyError):
        payload={"status":"unavailable","source":"OpenStreetMap / Overpass","geometries":[]}
        ttl=60
    with _street_geometry_lock:
        if len(_street_geometry_cache)>=128:
            _street_geometry_cache.clear()
        _street_geometry_cache[key]=(now+ttl,payload)
    return jsonify(payload)

if __name__=="__main__":
    app.run(host="0.0.0.0",port=5000,debug=False)
