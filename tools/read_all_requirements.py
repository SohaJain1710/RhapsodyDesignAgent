"""
read_all_requirements.py
-------------------------
Reads ALL requirements for a component from the AB12Requirements::SRS
subtree, recursively, skipping headings and other non-requirement elements.

Since State tags are not populated in this project, ALL non-heading
requirements are returned (filtering by "approved" state is not applicable
when the state field is unset/default for all requirements).

Output format:
{
  "component": "rb_sdm_SafeDataMgt",
  "srs_package": "SRS_SDM_SafeDataMgt",
  "requirements": [
    {
      "id":          "SRS_SDM_217",
      "guid":        "GUID ...",
      "description": "The component shall ...",
      "stereotypes": ["fromAB12SRSElement", "AB12SRSElement"],
      "state":       "---",
      "path":        "SRS_SDM_SafeDataMgt::SRS_SDM_217"
    },
    ...
  ],
  "count": 42
}

Usage:
    python read_all_requirements.py --component rb_sdm_SafeDataMgt
    python read_all_requirements.py --component rb_sdm_SafeDataMgt --state approved
"""
import rhapsody_connect  # connect to the running Rhapsody (repairs COM cache, picks instance with open project)
import sys
import os
import json
import argparse
import win32com.client

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def get_rhapsody():
    rhapsody = rhapsody_connect.get_active_rhapsody()
    project  = rhapsody.activeProject()
    if not project:
        raise RuntimeError("No active project")
    return rhapsody, project


HEADING_STEREOTYPES = {
    "AB12HeadingRequirement",
    "AB12Section",
    "AB12Chapter",
}

# Confirmed skip list from probe (117 total, 81 real requirements):
# AB12HeadingRequirement (30) — section headings, not requirements
# AB12Definition (6) — definitions, not requirements
# Everything else is a real requirement:
#   AB12FunctionalRequirement (17)
#   AB12NonFunctionalRequirement (26)
#   AB12ComponentRequirement (18)
#   AB12CommentRequirement (16)
#   AB12UseCaseRequirement (4)
SKIP_STEREOTYPES = HEADING_STEREOTYPES | {
    "AB12Definition",
}

# What we keep — for documentation / future filtering
REQUIREMENT_STEREOTYPES = {
    "AB12FunctionalRequirement",
    "AB12NonFunctionalRequirement",
    "AB12ComponentRequirement",
    "AB12CommentRequirement",
    "AB12UseCaseRequirement",
}


def get_req_state(req_elem):
    """Read the State tag value. Returns '---' if unset."""
    try:
        tag = req_elem.getTag("State")
        return str(tag.value or "---").strip()
    except:
        return "---"


def get_req_description(req_elem):
    """Read requirement text from specification property."""
    for attr in ["specification", "body", "description"]:
        try:
            val = getattr(req_elem, attr)
            if callable(val): val = val()
            if val and str(val).strip():
                return str(val).strip()
        except:
            pass
    return ""


def get_req_stereotypes(req_elem):
    try:
        sts = req_elem.stereotypes
        return [sts.Item(i).name for i in range(1, sts.Count + 1)]
    except:
        return []


def collect_requirements_recursive(pkg, results, filter_state=None, depth=0, max_depth=20):
    """
    Walk the package tree recursively, collecting all Requirement elements
    that are not headings/definitions. Uses getNestedElementsRecursive()
    on each sub-package for efficiency (same pattern as find_requirement.py,
    confirmed ~0.01s even on 1290 nested elements).
    """
    if depth > max_depth:
        return

    try:
        nested = pkg.getNestedElementsRecursive()
        for i in range(1, nested.Count + 1):
            e = nested.Item(i)
            try:
                if e.metaClass != "Requirement":
                    continue

                sts_names = get_req_stereotypes(e)

                # Skip headings, sections, definitions
                if any(s in SKIP_STEREOTYPES for s in sts_names):
                    continue

                state = get_req_state(e)

                # Apply state filter if requested
                if filter_state and state.lower() != filter_state.lower():
                    continue

                try:
                    guid = str(e.GUID)
                except:
                    guid = ""

                try:
                    path = e.getFullPathName()
                except:
                    path = e.name

                # Derive requirement type from stereotype
                req_type = "requirement"
                for st in sts_names:
                    if st.startswith("AB12") and st.endswith("Requirement") \
                            and st != "AB12HeadingRequirement":
                        req_type = st.replace("AB12", "").replace("Requirement", "").lower()
                        break

                results.append({
                    "id"          : e.name,
                    "guid"        : guid,
                    "text"        : get_req_description(e),
                    "type"        : req_type,
                    "state"       : state,
                    "path"        : path,
                })
            except:
                pass
    except Exception as ex:
        print(f"[ReadAllReq] getNestedElementsRecursive failed on "
              f"{pkg.name}: {ex}", file=sys.stderr)


def _component_short_name(component_name: str) -> str:
    # "rb_sdm_SafeDataMgt" -> "SafeDataMgt" (SRS folders are named SRS_SDM_SafeDataMgt)
    parts = component_name.split("_")
    return parts[2] if len(parts) >= 3 else (parts[-1] if parts else component_name)


# Explicit SRS package name(s) per component (set when the user gives "srs=...")
_SRS_OVERRIDE: dict = {}
_PKG_CACHE: dict = {}
# {component: {package name: [full paths]}} when a name exists in several places
LAST_AMBIGUITY: dict = {}


def _norm_name(text: str) -> str:
    """Name for matching: lower case, no separators, common abbreviations unified
    ('CustSwitchMgmt' == 'CustSwitchMgt' == 'Cust_Switch_Management')."""
    import re
    t = re.sub(r"[^a-z0-9]", "", str(text).lower())
    for long, short in (("management", "mgt"), ("mgmt", "mgt"), ("mngt", "mgt"),
                        ("manager", "mgr")):
        t = t.replace(long, short)
    return t


def _split_ambiguous(component_name: str, hits: list) -> list:
    """Same package NAME at several paths = different projects/versions -> do not
    merge them; remember the ambiguity and drop those hits. Different names
    (e.g. ..._Part1 / ..._Part2) are all kept."""
    by_name = {}
    for pkg, path in hits:
        by_name.setdefault(pkg.name.lower(), []).append((pkg, path))
    keep, amb = [], {}
    for name, items in by_name.items():
        if len({p for _, p in items}) > 1:
            amb[items[0][0].name] = [p for _, p in items]
        else:
            keep += items
    if amb:
        LAST_AMBIGUITY[component_name] = amb
        print(f"[ReadAllReq] Ambiguous SRS package name(s): {amb}", file=sys.stderr)
    return [] if amb else keep


def _norm_srs_names(srs_names) -> list:
    """Names (or full paths like 'CustRequirements::STLA::SRS_X') as given."""
    if not srs_names:
        return []
    if isinstance(srs_names, str):
        srs_names = srs_names.split(",")
    return [str(n).strip().strip('"').strip("'").strip() for n in srs_names if str(n).strip()]


def set_srs_names(component_name: str, srs_names) -> None:
    """Remember explicit SRS package names for a component (used by every lookup
    in this process, e.g. requirement links of AD actions)."""
    names = _norm_srs_names(srs_names)
    if names:
        _SRS_OVERRIDE[component_name] = names
    else:
        _SRS_OVERRIDE.pop(component_name, None)


def _all_packages(project) -> list:
    """[(package, full path)] of EVERY package in the model (cached per run).

    Customer SRS packages are not always <Top>::SRS::<Name> - they can sit deeper
    (e.g. CustRequirements::STLA::SRS::SRS_STLA_VIN_...) or under a parent that is
    not named 'SRS', so the whole model is searched."""
    try:
        key = str(project.GUID)
    except Exception:
        key = id(project)
    if key in _PKG_CACHE:
        return _PKG_CACHE[key]
    pkgs = []
    try:                                    # fast path: one Rhapsody call
        nested = project.getNestedElementsByMetaClass("Package", 1)
        for i in range(1, nested.Count + 1):
            p = nested.Item(i)
            try:
                path = p.getFullPathName()
            except Exception:
                path = p.name
            pkgs.append((p, path))
    except Exception:
        def walk(parent, prefix, depth):     # fallback: walk the package tree
            if depth > 15:
                return
            try:
                children = [parent.packages.Item(i) for i in range(1, parent.packages.Count + 1)]
            except Exception:
                return
            for c in children:
                path = f"{prefix}::{c.name}" if prefix else c.name
                pkgs.append((c, path))
                walk(c, path, depth + 1)
        walk(project, "", 0)
    _PKG_CACHE[key] = pkgs
    return pkgs


def _srs_candidates(project) -> list:
    """[(package, full path)] of SRS packages anywhere in the model: packages whose
    name starts with 'SRS' and children of any package named 'SRS'. Only the
    outermost one counts (chapter packages inside an SRS package do not)."""
    pkgs = _all_packages(project)
    srs_parents = {path for p, path in pkgs if p.name == "SRS"}
    cands = []
    for p, path in pkgs:
        if p.name == "SRS":
            continue
        parent = path.rsplit("::", 1)[0] if "::" in path else ""
        if p.name.upper().startswith("SRS") or parent in srs_parents:
            cands.append((p, path))
    paths = [c[1] for c in cands]
    return [c for c in cands if not any(c[1].startswith(o + "::") for o in paths if o != c[1])]


def list_srs_packages(project) -> list:
    """Full paths of all SRS packages in the model (for messages)."""
    return [path for _, path in _srs_candidates(project)]


def _words(name: str) -> list:
    """'rb_dcs_DataCollectorSystem' -> ['dcs', 'data', 'collector', 'system']."""
    import re
    parts = []
    for chunk in re.split(r"[_\W]+", str(name)):
        parts += re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", chunk)
    return [p.lower() for p in parts if p and p.lower() not in ("rb", "srs") and not p.isdigit()]


def component_kind(component_name: str) -> str:
    """'customer' for customer-specific components (rb_vin_CustVINManagement), else 'core asset'."""
    return "customer" if "cust" in _words(component_name) else "core asset"


def package_kind(path: str) -> str:
    """'customer' if the SRS package lives under a Cust... package, else 'core asset'."""
    return "customer" if any(seg.lower().startswith("cust") for seg in str(path).split("::")[:-1]) \
        else "core asset"


def suggest_srs_packages(project, component_name, limit: int = 5, kind_of: str = None) -> list:
    """SRS packages most similar to the component name (best first), as
    [{"name", "path", "kind"}]. Packages of the same kind as the component
    (customer vs core asset) rank first. Name similarity only - not a recommendation."""
    import difflib
    comp = _words(component_name)
    if not comp:
        return []
    want_kind = component_kind(kind_of or component_name)
    abbrev = comp[0] if len(comp) > 1 else ""          # e.g. 'dcs' in rb_dcs_...
    scored = []
    for _, path in _srs_candidates(project):
        name = path.split("::")[-1]
        words = _words(name)
        shared = set(comp) & set(words)
        score = sum(len(w) for w in shared if len(w) > 2)
        if abbrev and abbrev in words:
            score += 10
        # spelling similarity of the whole name (catches typos like "DataColector")
        score += 20 * difflib.SequenceMatcher(None, "".join(comp), "".join(words)).ratio()
        if score > 12:
            kind = package_kind(path)
            scored.append((kind == want_kind, score, -abs(len(words) - len(comp)),
                           {"name": name, "path": path, "kind": kind}))
    scored.sort(key=lambda x: x[:3], reverse=True)
    return [x[3] for x in scored[:limit]]


def find_srs_packages(project, component_name, srs_names=None):
    """SRS packages of a component, searched in the WHOLE model.

    srs_names : explicit SRS package name(s) or full path(s) — exact name anywhere
                in the model first (case-insensitive), then path suffix, else
                "contains" among SRS packages. Defaults to the names set with
                set_srs_names() for the component.
    Without names: SRS packages whose name contains the component's short name.
    Returns [(package, full path), ...]."""
    LAST_AMBIGUITY.pop(component_name, None)
    wanted = _norm_srs_names(srs_names) or _SRS_OVERRIDE.get(component_name, [])
    if wanted:
        return _split_ambiguous(component_name, _find_named_srs(project, wanted))
    short = _norm_name(_component_short_name(component_name))
    found = [(p, path) for p, path in _srs_candidates(project) if short in _norm_name(p.name)]
    found = _split_ambiguous(component_name, found)
    if not found:
        print(f"[ReadAllReq] No SRS package matching '{short}' in the model. "
              f"Available: {list_srs_packages(project)}", file=sys.stderr)
    else:
        print(f"[ReadAllReq] SRS packages for {component_name}: {[l for _, l in found]}",
              file=sys.stderr)
    return found


def _find_named_srs(project, wanted: list) -> list:
    pkgs = _all_packages(project)
    cands = _srs_candidates(project)
    found, seen = [], set()
    for name in wanted:
        low = name.lower()
        if "::" in name:                    # full or partial path
            hits = [x for x in pkgs if x[1].lower() == low or x[1].lower().endswith("::" + low)]
            name_part = name.split("::")[-1].lower()
        else:
            hits, name_part = [], low
        hits = hits or [x for x in pkgs if x[0].name.lower() == name_part]           # exact, anywhere
        hits = hits or [x for x in cands if _norm_name(name_part) == _norm_name(x[0].name)]
        hits = hits or [x for x in cands if name_part in x[0].name.lower()]                 # contains
        hits = hits or [x for x in cands if _norm_name(name_part) in _norm_name(x[0].name)]  # contains, abbrev.
        if not hits:
            print(f"[ReadAllReq] SRS package '{name}' not found in the model", file=sys.stderr)
        for pkg, path in hits:
            if path not in seen:
                seen.add(path)
                found.append((pkg, path))
    print(f"[ReadAllReq] SRS packages (given {wanted}): {[l for _, l in found]}", file=sys.stderr)
    return found


def find_srs_package(project, component_name):
    """Backward compatible: the first matching SRS package (prefer find_srs_packages)."""
    pkgs = find_srs_packages(project, component_name)
    return (pkgs[0][0], pkgs[0][1]) if pkgs else (None, None)


def collect_all_requirements(project, component_name, filter_state=None, srs_names=None):
    """Requirements from ALL SRS packages of the component (or of the given SRS
    package names), de-duplicated. Returns (requirements, [package labels])."""
    pkgs = find_srs_packages(project, component_name, srs_names)
    reqs, by_guid, by_id = [], set(), {}
    for pkg, label in pkgs:
        part = []
        collect_requirements_recursive(pkg, part, filter_state=filter_state)
        for r in part:
            if r.get("guid") and r["guid"] in by_guid:
                continue            # same element reached twice
            if r["id"] in by_id:
                print(f"[ReadAllReq] Requirement {r['id']} exists in {by_id[r['id']]} and "
                      f"{label} - keeping the first", file=sys.stderr)
                continue
            if r.get("guid"):
                by_guid.add(r["guid"])
            by_id[r["id"]] = label
            r["srs_package"] = label
            reqs.append(r)
    return reqs, [l for _, l in pkgs]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--component", required=True)
    parser.add_argument("--state", default=None,
                        help="Filter by state value (e.g. 'approved'). "
                             "Omit to return all requirements.")
    parser.add_argument("--output", default=None)
    parser.add_argument("--srs", default=None,
                        help="SRS package name(s) when they differ from the component name")
    args = parser.parse_args()

    _, project = get_rhapsody()

    requirements, srs_names = collect_all_requirements(project, args.component,
                                                       filter_state=args.state, srs_names=args.srs)
    srs_pkg_name = ", ".join(srs_names)
    if not srs_names:
        print(json.dumps({
            "component": args.component,
            "error": "SRS package not found",
            "requirements": [],
            "count": 0,
        }))
        sys.exit(1)


    print(f"[ReadAllReq] Found {len(requirements)} requirement(s)", file=sys.stderr)

    result = {
        "component"  : args.component,
        "srs_package": srs_pkg_name,
        "requirements": requirements,
        "count"      : len(requirements),
    }

    output_json = json.dumps(result, indent=2, ensure_ascii=False)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(output_json)
        print(f"[ReadAllReq] Saved to {args.output}", file=sys.stderr)
    else:
        print(output_json)
