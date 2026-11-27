"""
Template Strategies API — gestion visuelle des stratégies.

Templates  : sections de strategies.ini sans '__'
Instances  : sections de strategies.ini avec '__' (format: template__profile__challenge)
"""

from fastapi import APIRouter, HTTPException, Body
from typing import Any, Dict, List, Optional
import logging
from configobj import ConfigObj

from app.utils.paths import STRATEGIES_INI_PATH_STR, GSGUI_INI_PATH_STR
from app.services.command_schema import (
    COMMAND_SCHEMA,
    parse_template_commands,
    serialize_template_commands,
    make_instance_name,
    is_instance,
    split_instance_name,
    parse_command_line,
    serialize_command,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def _load_strategies() -> ConfigObj:
    return ConfigObj(STRATEGIES_INI_PATH_STR, encoding="utf-8")


def _save_strategies(cfg: ConfigObj):
    cfg.write()


def _strategies_in_use() -> Dict[str, List[str]]:
    """Noms de stratégies utilisés par une stratégie programmée (gsgui.ini, tous profils)
    → {strategy_name: ["profil/challenge", ...]}"""
    used: Dict[str, List[str]] = {}
    try:
        g = ConfigObj(GSGUI_INI_PATH_STR, encoding="utf-8")
        for pid, pdata in (g.get("players") or {}).items():
            if not isinstance(pdata, dict):
                continue
            for cid, sdata in (pdata.get("scheduled_strategies") or {}).items():
                if isinstance(sdata, dict) and sdata.get("strategy_name"):
                    used.setdefault(sdata["strategy_name"], []).append(f"{pid}/{cid}")
    except Exception as e:
        logger.error(f"❌ Lecture gsgui.ini impossible: {e}")
        raise
    return used


def purge_orphan_instances() -> Dict[str, Any]:
    """Supprime de strategies.ini les instances Stratégie+ (modele__profil__challenge)
    qui ne sont plus utilisées par aucune stratégie programmée. Sauvegarde avant écriture."""
    import shutil
    from datetime import datetime
    used = _strategies_in_use()
    cfg = _load_strategies()
    orphans = [n for n in cfg.keys() if is_instance(n) and n not in used]
    backup = None
    if orphans:
        backup = f"{STRATEGIES_INI_PATH_STR}.bak-{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        shutil.copy2(STRATEGIES_INI_PATH_STR, backup)
        for n in orphans:
            del cfg[n]
        _save_strategies(cfg)
        logger.info(f"🧹 {len(orphans)} instance(s) orpheline(s) supprimée(s) de strategies.ini (sauvegarde: {backup})")
    return {"removed": orphans, "kept_in_use": sorted(n for n in used if is_instance(n)), "backup": backup}


def _section_to_template(name: str, section: Dict) -> Dict[str, Any]:
    commands = parse_template_commands(section)
    info = split_instance_name(name)

    # Handle schedule_when which might be a list if it contains commas
    schedule_when_raw = section.get("schedule_when", "")
    if isinstance(schedule_when_raw, list):
        # ConfigObj parsed it as list due to comma - rejoin it
        schedule_when = ", ".join(schedule_when_raw).strip('"')
    else:
        schedule_when = schedule_when_raw.strip('"') if schedule_when_raw else ""

    # Handle description which might also be a list
    description_raw = section.get("description", "")
    if isinstance(description_raw, list):
        description = ", ".join(description_raw).strip('"')
    else:
        description = description_raw.strip('"') if description_raw else ""

    return {
        "name": name,
        "description": description,
        "schedule_when": schedule_when,
        "commands": commands,
        "is_instance": info is not None,
        "template_name": info[0] if info else None,
        "profile_id":    info[1] if info else None,
        "challenge_id":  info[2] if info else None,
    }


# ─────────────────────────────────────────────────────────────
#  Schema
# ─────────────────────────────────────────────────────────────

@router.get("/command-schema")
def get_command_schema():
    """Retourne le schéma des commandes pour le frontend."""
    return {"schema": COMMAND_SCHEMA}


# ─────────────────────────────────────────────────────────────
#  Templates
# ─────────────────────────────────────────────────────────────

@router.get("/templates")
def list_templates(instances: bool = False):
    """
    Liste les templates (et optionnellement les instances).
    - instances=false (défaut) : templates seulement
    - instances=true           : tout
    """
    cfg = _load_strategies()
    result = []
    for name, section in cfg.items():
        if not isinstance(section, dict):
            continue
        if not instances and is_instance(name):
            continue
        result.append(_section_to_template(name, section))
    return {"templates": result}


@router.get("/templates/{name:path}")
def get_template(name: str):
    cfg = _load_strategies()
    if name not in cfg:
        raise HTTPException(status_code=404, detail=f"Template '{name}' introuvable")
    return _section_to_template(name, cfg[name])


@router.post("/templates/{name:path}/clone")
def clone_template(
    name: str,
    profile_id: str = Body(...),
    challenge_id: str = Body(...),
):
    """
    Clone un template en instance : {name}__{profile_id}__{challenge_id}.
    Si l'instance existe déjà elle est écrasée.
    """
    cfg = _load_strategies()
    if name not in cfg:
        raise HTTPException(status_code=404, detail=f"Template '{name}' introuvable")

    instance_name = make_instance_name(name, profile_id, challenge_id)

    # Copier la section
    src = cfg[name]
    cfg[instance_name] = {}
    for k, v in src.items():
        cfg[instance_name][k] = v

    _save_strategies(cfg)
    logger.info(f"✅ Template '{name}' cloné en '{instance_name}'")
    return _section_to_template(instance_name, cfg[instance_name])


@router.put("/templates/{name:path}")
def update_template(
    name: str,
    description: Optional[str] = Body(None),
    commands: Optional[List[Dict[str, Any]]] = Body(None),
    schedule_when: Optional[str] = Body(None),
):
    """Met à jour description et/ou commandes d'un template ou d'une instance."""
    cfg = _load_strategies()
    if name not in cfg:
        # Créer si inexistant
        cfg[name] = {}

    section = cfg[name]

    if description is not None:
        section["description"] = description

    if schedule_when is not None:
        if schedule_when.strip():
            section["schedule_when"] = schedule_when.strip()
        else:
            # Remove schedule_when if empty
            if "schedule_when" in section:
                del section["schedule_when"]

    if commands is not None:
        # Supprimer anciennes clés numériques
        old_keys = [k for k in list(section.keys()) if k.isdigit()]
        for k in old_keys:
            del section[k]
        # Écrire nouvelles
        serialized = serialize_template_commands(commands)
        for k, v in serialized.items():
            section[k] = v

    _save_strategies(cfg)
    logger.info(f"✅ Template '{name}' mis à jour")
    return _section_to_template(name, cfg[name])


@router.delete("/templates/{name:path}")
def delete_template(name: str, force: bool = False):
    """
    Supprime une section. Par défaut refuse de supprimer un template pur
    (uniquement des instances). Passer force=true pour forcer.
    """
    cfg = _load_strategies()
    if name not in cfg:
        raise HTTPException(status_code=404, detail=f"'{name}' introuvable")

    if not is_instance(name) and not force:
        raise HTTPException(
            status_code=400,
            detail="Refus de supprimer un template pur. Passer force=true pour forcer."
        )

    used = _strategies_in_use().get(name)
    if used:
        raise HTTPException(
            status_code=409,
            detail=f"'{name}' est utilisée par une stratégie en cours ({', '.join(used)}) — annule-la d'abord."
        )

    del cfg[name]
    _save_strategies(cfg)
    logger.info(f"🗑️ '{name}' supprimé")
    return {"deleted": name}


@router.post("/strategies-maintenance/purge-instances")
def purge_instances():
    """Ménage : supprime les instances Stratégie+ qui ne servent plus."""
    return purge_orphan_instances()


# ─────────────────────────────────────────────────────────────
#  Parse / Serialize helpers (utilisés par le frontend live)
# ─────────────────────────────────────────────────────────────

@router.post("/parse-command")
def parse_command(line: str = Body(..., embed=True)):
    """Parse une ligne brute en dict structuré."""
    try:
        return parse_command_line(line)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/serialize-command")
def serialize_cmd(command: Dict[str, Any] = Body(...)):
    """Sérialise un dict structuré en ligne INI."""
    try:
        return {"line": serialize_command(command)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
