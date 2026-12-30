#!/usr/bin/env python3
# Malwarebytes 5.x LicenseConfig patcher (Standard / Plus / Total)
# Usage (admin shell):
#   python patch_license.py --check
#   python patch_license.py --dry-run [--plan total|plus|standard]
#   python patch_license.py --write   [--plan total|plus|standard]   (service must be stopped)
#   python patch_license.py --verify-plan --plan total               (exit 0 if config matches plan)
#
# Format: <HMAC-SHA256 hex upper>\r\n<body JSON>
# key = SHA1(MachineGuid.encode('utf-16le')).hexdigest().encode('ascii')
# hmac = HMAC-SHA256(key, body with CRLF normalised to LF).hexdigest().upper()

import argparse
import datetime
import hashlib
import hmac
import json
import os
import shutil
import sys
import winreg

CFG = r"C:\ProgramData\Malwarebytes\MBAMService\config\LicenseConfig.json"
BACKUP_DIR = os.path.join(os.environ.get("TEMP", r"C:\Windows\Temp"), "mb_license_backups")

# plan -> (premium licensed, privacy licensed, identity fields)
PLANS = {
    "standard": {"premium": True, "privacy": False, "identity": False},
    "plus": {"premium": True, "privacy": True, "identity": False},
    "total": {"premium": True, "privacy": True, "identity": True},
}

PREMIUM_FREE = {
    "enhancedAutoRenew": "", "entitlementAutoRenew": "", "entitlementEndDate": "",
    "entitlementFeatures": "", "entitlementGraceTermDays": 0, "entitlementProductsCode": "",
    "entitlementProductsCustomerType": "", "entitlementProductsName": "",
    "entitlementStartDate": "", "entitlementTermLength": 0, "entitlementTermType": "",
    "entitlementVolumeAvailable": 0, "entitlementVolumePurchased": 0, "entitlementVolumeUsed": 0,
    "expirationDate": "", "licenseState": "free", "moduleName": "premium",
    "ownership": "", "schemaVersion": 1, "trialEndDate": "", "trialStartDate": "",
    "trialStatus": "trial_available", "trialStopAllowed": False, "trialType": "",
    "trialUsed": True, "userCancelled": True,
}

PRIVACY_FREE = {
    "enhancedAutoRenew": "", "entitlementAutoRenew": "", "entitlementEndDate": "",
    "entitlementFeatures": "", "entitlementGraceTermDays": 0, "entitlementProductsCode": "",
    "entitlementProductsCustomerType": "", "entitlementProductsName": "",
    "entitlementStartDate": "", "entitlementTermLength": 0, "entitlementTermType": "",
    "entitlementVolumeAvailable": 0, "entitlementVolumePurchased": 0, "entitlementVolumeUsed": 0,
    "expirationDate": "", "freeStatus": "signInRequired", "licenseState": "free",
    "moduleName": "privacy", "ownership": "", "schemaVersion": 1, "trialEndDate": "",
    "trialStartDate": "", "trialStatus": "trial_unavailable", "trialStopAllowed": False,
    "trialType": "", "trialUsed": False, "userCancelled": True,
}


def machine_guid():
    k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography")
    guid, _ = winreg.QueryValueEx(k, "MachineGuid")
    return str(guid)


def hmac_key():
    return hashlib.sha1(machine_guid().encode("utf-16le")).hexdigest().encode("ascii")


def compute_digest(body: bytes) -> str:
    lf = body.replace(b"\r\n", b"\n")
    return hmac.new(hmac_key(), lf, hashlib.sha256).hexdigest().upper()


def split_file(raw: bytes):
    nl = raw.find(b"\n")
    if nl < 0:
        raise ValueError("no header newline")
    head = raw[:nl].decode("latin1").strip()
    body = raw[nl + 1:]
    return head, body


def load_body(path):
    raw = open(path, "rb").read()
    head, body = split_file(raw)
    return head, body, json.loads(body.decode("utf-8"))


def patch_module(mod: dict, name: str, product_name: str, start: str, end: str):
    mod["licenseState"] = "licensed"
    mod["moduleName"] = name
    mod["entitlementStartDate"] = start
    mod["entitlementEndDate"] = end
    mod["expirationDate"] = end
    mod["entitlementTermType"] = "subscription"
    mod["entitlementTermLength"] = 1
    mod["entitlementProductsCode"] = "MBAM-C"
    mod["entitlementProductsCustomerType"] = "consumer"
    mod["entitlementProductsName"] = product_name
    mod["entitlementGraceTermDays"] = 0
    mod["entitlementAutoRenew"] = "true"
    mod["enhancedAutoRenew"] = "true"
    mod["ownership"] = "primary"
    mod["entitlementVolumeAvailable"] = 3
    mod["entitlementVolumePurchased"] = 3
    mod["entitlementVolumeUsed"] = 1
    mod["userCancelled"] = False
    mod["trialUsed"] = True
    mod["trialStatus"] = "trial_unavailable"
    mod["trialStopAllowed"] = False
    mod["trialStartDate"] = ""
    mod["trialEndDate"] = ""
    mod["trialType"] = ""
    mod.pop("freeStatus", None)
    return mod


def build_licensed(d: dict, plan: str) -> dict:
    spec = PLANS[plan]
    now = datetime.datetime.now(datetime.timezone.utc)
    start = "2026-12-01T00:00:00.000+00:00"
    end = "2036-12-01T00:00:00.000+00:00"
    plan_label = {"standard": "Malwarebytes Standard", "plus": "Malwarebytes Plus", "total": "Malwarebytes Total"}[plan]

    d["licenseState"] = "licensed"
    d["entitlementStatus"] = "active"
    d["entitlementStartDate"] = start
    d["entitlementEndDate"] = end
    d["expirationDate"] = end
    d["entitlementTermType"] = "subscription"
    d["entitlementTermLength"] = 1
    d["entitlementProductsCode"] = "MBAM-C"
    d["entitlementProductsCustomerType"] = "consumer"
    d["entitlementProductsName"] = plan_label
    d["productFriendlyName"] = plan_label
    d["premiumEntitlementFriendlyName"] = "Malwarebytes Standard" if plan == "standard" else ("Malwarebytes Plus" if plan == "plus" else "Malwarebytes Total")
    d["privacyEntitlementFriendlyName"] = "Malwarebytes Privacy" if spec["privacy"] else ""
    d["entitlementAutoRenew"] = "true"
    d["entitlementEnhancedAutoRenew"] = "true"
    d["entitlementGraceTermDays"] = 0
    d["entitlementVolumeAvailable"] = 3
    d["entitlementVolumePurchased"] = 3
    d["entitlementVolumeUsed"] = 1
    d["userCancelled"] = False
    d["trialUsed"] = True
    d["trialStatus"] = "trial_unavailable"
    d["trialStartDate"] = ""
    d["trialEndDate"] = ""
    d["daysSincePurchase"] = 0
    d["lastContactDate"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    d["lastLicensingError"] = 0
    d["graceTermDays"] = 0

    if spec["premium"]:
        prem = json.loads(d["premiumModule"]) if d.get("premiumModule") else dict(PREMIUM_FREE)
        patch_module(prem, "premium", "Malwarebytes Premium", start, end)
        if plan == "plus":
            prem["entitlementProductsName"] = "Malwarebytes Plus"
        elif plan == "total":
            prem["entitlementProductsName"] = "Malwarebytes Total"
        d["premiumModule"] = json.dumps(prem, ensure_ascii=False, separators=(",", ":"))
    else:
        d["premiumModule"] = json.dumps(dict(PREMIUM_FREE), ensure_ascii=False, separators=(",", ":"))

    if spec["privacy"]:
        priv = json.loads(d["privacyModule"]) if d.get("privacyModule") else dict(PRIVACY_FREE)
        patch_module(priv, "privacy", "Malwarebytes Privacy", start, end)
        priv["trialUsed"] = False
        if plan == "total":
            priv["entitlementProductsName"] = "Malwarebytes Total"
        d["privacyModule"] = json.dumps(priv, ensure_ascii=False, separators=(",", ":"))
    else:
        d["privacyModule"] = json.dumps(dict(PRIVACY_FREE), ensure_ascii=False, separators=(",", ":"))

    if spec["identity"]:
        d["idtpStatus"] = "activated"
        d["pdrStatus"] = "activated"
        d["idtpPlan"] = "total"
        d["idtpOwnership"] = "primary"
        d["idtpEnrolledAt"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        d["idtpSsoUrl"] = "https://my.malwarebytes.com/idtp/sso"
        d["idtpSubscriptionId"] = "total-identity-protection"
    else:
        d["idtpStatus"] = ""
        d["pdrStatus"] = ""
        d["idtpPlan"] = ""
        d["idtpOwnership"] = ""
        d["idtpEnrolledAt"] = ""
        d["idtpSsoUrl"] = ""
        d["idtpSubscriptionId"] = ""
    return d


def state_matches_plan(d: dict, plan: str) -> bool:
    spec = PLANS[plan]
    if d.get("licenseState") != "licensed" or d.get("entitlementStatus") != "active":
        return False
    try:
        prem = json.loads(d.get("premiumModule", "{}"))
        priv = json.loads(d.get("privacyModule", "{}"))
    except Exception:
        return False
    if (prem.get("licenseState") == "licensed") != spec["premium"]:
        return False
    if (priv.get("licenseState") == "licensed") != spec["privacy"]:
        return False
    idtp = str(d.get("idtpStatus", "")).strip().lower()
    pdr = str(d.get("pdrStatus", "")).strip().lower()
    if spec["identity"]:
        if idtp not in ("activated", "enrolled"):
            return False
        if pdr != "activated":
            return False
    else:
        if idtp in ("activated", "enrolled"):
            return False
        if pdr == "activated":
            return False
    return True


def serialize(d: dict) -> bytes:
    pretty = json.dumps(d, ensure_ascii=False, indent=3)
    # Poco writes CRLF on Windows; loader normalises to LF for the HMAC
    return pretty.replace("\n", "\r\n").encode("utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--verify-plan", action="store_true")
    ap.add_argument("--plan", choices=sorted(PLANS), default="total")
    ap.add_argument("--config", default=CFG)
    args = ap.parse_args()

    if not (args.check or args.dry_run or args.write or args.verify_plan):
        ap.print_help()
        return 2

    head, body, d = load_body(args.config)
    calc = compute_digest(body)
    print(f"config: {args.config}")
    print(f"machineGuid: {machine_guid()}")
    print(f"stored digest: {head}")
    print(f"calc digest:   {calc}")
    digest_ok = head.upper() == calc.upper()
    print(f"digest match:  {digest_ok}")
    if args.check:
        return 0 if digest_ok else 1
    if args.verify_plan:
        ok = digest_ok and state_matches_plan(d, args.plan)
        print(f"plan {args.plan} ok: {ok}")
        return 0 if ok else 1

    patched = build_licensed(json.loads(json.dumps(d)), args.plan)
    new_body = serialize(patched)
    digest = compute_digest(new_body)
    print(f"plan:          {args.plan}")
    print(f"new digest:    {digest}")
    print(f"new body bytes: {len(new_body)}")
    for k in ("licenseState", "entitlementStatus", "entitlementProductsName",
              "entitlementStartDate", "entitlementEndDate", "expirationDate",
              "entitlementTermType", "userCancelled", "trialStatus"):
        print(f"  {k}: {d.get(k)!r} -> {patched.get(k)!r}")
    for mk in ("premiumModule", "privacyModule"):
        mm = json.loads(patched[mk])
        print(f"  {mk}: state={mm.get('licenseState')} end={mm.get('entitlementEndDate')} name={mm.get('moduleName')}")
    print(f"  idtpStatus: {patched.get('idtpStatus')!r} pdrStatus: {patched.get('pdrStatus')!r} idtpPlan: {patched.get('idtpPlan')!r}")

    if args.dry_run:
        return 0

    if args.write:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = os.path.join(BACKUP_DIR, f"LicenseConfig.{stamp}.bak.json")
        shutil.copy2(args.config, backup)
        print(f"backup: {backup}")
        data = digest.encode("ascii") + b"\r\n" + new_body
        try:
            with open(args.config, "r+b") as f:
                f.seek(0)
                f.write(data)
                f.truncate()
        except PermissionError as e:
            print(f"PERMISSION DENIED writing config (run elevated): {e}")
            return 5
        # verify round trip
        h2, b2, d2 = load_body(args.config)
        ok = h2.upper() == compute_digest(b2).upper()
        print(f"written: {len(data)} bytes, roundtrip digest ok={ok}, licenseState={d2.get('licenseState')}")
        return 0 if ok else 6
    return 0


if __name__ == "__main__":
    sys.exit(main())
