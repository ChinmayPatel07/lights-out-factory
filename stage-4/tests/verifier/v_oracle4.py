"""Independent reference model of stage 4: what is known is a log of accepted requests, and every
read is recomputed from that log in the order the specification gives (by `day`, requests with
the same `day` by the order accepted), cut where `known` says."""
import copy

import v_versions as vv
from v_oracle import Oracle, fix_days, inside, key_of

LATE = 14


class Oracle4(Oracle):
    def __init__(self, deployments, late=LATE):
        super().__init__(deployments)
        self.late = late
        self.log = []               # every accepted 200/201 request: {"pos", "day", "kind", ...}
        self.base = {d: {"crit": dep["crit"], "windows": list(dep["windows"])}
                     for d, dep in self.deployments.items()}
        self.floor = None           # the highest day a stage-1/2/3 import recorded (D-27)
        self.history_floor = None   # the as_of floor of D-19 (stage-1/2 documents)
        self.acceptances = []       # {"pos", "d", "a", "from", "until"}
        self._current()

    # -- the log -----------------------------------------------------------------------
    def _accept(self, day, status, **fact):
        self.day = max(self.day, day)
        self.log.append({"pos": len(self.log), "day": day, "kind": "other", **fact})
        self._current()
        return status, None

    def _remember(self):
        pass

    def _sync(self, day):
        pass

    def _current(self):
        """What the base class's rule-3/4 search reads: the state at the end of everything."""
        view = self.view()
        for d, dep in self.deployments.items():
            dep["packages"] = view["deployments"][d]["packages"]
            dep["crit"] = view["deployments"][d]["crit"]
            dep["windows"] = view["deployments"][d]["windows"]
            dep["last_scan"] = view["deployments"][d]["last_scan"]
        for a, adv in view["advisories"].items():
            self.advisories[a].update(ranges=adv["ranges"], severity=adv["severity"],
                                      exploited=adv["exploited_day"], withdrawn=adv["withdrawn"],
                                      amended=adv["amended"], withdrawn_day=adv["withdrawn_day"])
        self.open = {k: (v["opened"], v["fix_by"]) for k, v in view["open"].items()}
        self._view = view

    # -- the view: everything a read shows ---------------------------------------------
    def cut(self, known):
        """Positions before the first accepted request whose day is greater than `known`."""
        if known is None:
            return len(self.log)
        return next((f["pos"] for f in self.log if f["day"] > known), len(self.log))

    def view(self, as_of=None, known=None):
        day = self.day if as_of is None else as_of
        facts = [f for f in self.log[:self.cut(known)]]
        timeline = sorted((f for f in facts if f["day"] <= day), key=lambda f: (f["day"], f["pos"]))
        deps = {d: {"crit": b["crit"], "windows": list(b["windows"]), "packages": {},
                    "last_scan": None, "team": self.deployments[d]["team"]}
                for d, b in self.base.items()}
        advs = {}
        open_ = {}      # (d, a) -> {"opened": day}

        def holds(d, a):
            adv = advs.get(a)
            if adv is None or adv["withdrawn"]:
                return False
            running = deps[d]["packages"].get(adv["key"])
            return running is not None and inside(adv["key"][0], running, adv["ranges"])

        def refresh(pairs, at):
            for pair in pairs:
                if holds(*pair):
                    open_.setdefault(pair, {"opened": at})
                else:
                    open_.pop(pair, None)

        for f in timeline:
            kind = f["kind"]
            if kind == "advisory":
                advs[f["aid"]] = {"key": f["key"], "ranges": f["ranges"], "severity": f["severity"],
                                  "likelihood": f["likelihood"], "published": f["day"],
                                  "withdrawn": False, "amended": None, "withdrawn_day": None,
                                  "exploited_day": None, "sev_history": [(f["day"], f["severity"])]}
                refresh([(d, f["aid"]) for d in deps], f["day"])
            elif kind == "amend":
                adv = advs[f["aid"]]
                if f["ranges"] is not None:
                    adv["ranges"] = f["ranges"]
                if f["severity"] is not None:
                    adv["severity"] = f["severity"]
                adv["amended"] = f["day"]
                refresh([(d, f["aid"]) for d in deps], f["day"])
            elif kind == "withdraw":
                advs[f["aid"]]["withdrawn"] = True
                advs[f["aid"]]["withdrawn_day"] = f["day"]
                refresh([(d, f["aid"]) for d in deps], f["day"])
            elif kind == "scan":
                deps[f["d"]]["packages"] = dict(f["packages"])
                deps[f["d"]]["last_scan"] = max(deps[f["d"]]["last_scan"] or 0, f["day"]) \
                    if deps[f["d"]]["last_scan"] is not None else f["day"]
                refresh([(f["d"], a) for a in advs], f["day"])
            elif kind == "change":
                if f["crit"] is not None:
                    deps[f["d"]]["crit"] = f["crit"]
                if f["windows"] is not None:
                    deps[f["d"]]["windows"] = list(f["windows"])
        # flags count by their own exploited day, not by where they sit in the order
        for f in facts:
            if f["kind"] == "exploited" and f["aid"] in advs:
                advs[f["aid"]]["exploited_day"] = f["since"] if f["since"] is not None else f["day"]
        # the severity of the day read: the last amendment up to it, else as published
        severity = {}
        for a, adv in advs.items():
            last = [f for f in timeline if f["kind"] == "amend" and f["aid"] == a
                    and f["severity"] is not None]
            severity[a] = last[-1]["severity"] if last else adv["sev_history"][0][1]
        accepted = [x for x in self.acceptances if x["pos"] < self.cut(known)]
        for (d, a), exposure in open_.items():
            exposure["fix_by"] = exposure["opened"] + fix_days(severity[a])
        for a, adv in advs.items():
            adv["severity_on_day"] = severity[a]
        return {"day": day, "deployments": deps, "advisories": {
                    a: {**adv, "severity": adv["severity_on_day"]} for a, adv in advs.items()},
                "open": open_, "acceptances": accepted}

    # -- requests ------------------------------------------------------------------------
    def _stale(self, day, late=False):
        low = self.day - self.late if late else self.day
        if self.floor is not None and late:
            low = max(low, self.floor)
        return day < low

    def advisory(self, aid, package, ranges, severity, likelihood, day):
        if day < self.day:
            return 409, "stale_time"
        if aid in self.advisories:
            return 409, "already_exists"
        self.advisories[aid] = {"key": key_of(package), "ranges": ranges, "severity": severity,
                                "likelihood": likelihood, "published": day, "exploited": None,
                                "withdrawn": False}
        return self._accept(day, 201, kind="advisory", aid=aid, key=key_of(package),
                            ranges=ranges, severity=severity, likelihood=likelihood)

    def amend(self, aid, day, ranges=None, severity=None):
        if aid not in self.advisories:
            return 404, "not_found"
        if day < self.day:
            return 409, "stale_time"
        if self.advisories[aid]["withdrawn"]:
            return 409, "withdrawn"
        return self._accept(day, 200, kind="amend", aid=aid, ranges=ranges, severity=severity)

    def withdraw(self, aid, day):
        if aid not in self.advisories:
            return 404, "not_found"
        if day < self.day:
            return 409, "stale_time"
        if self.advisories[aid]["withdrawn"]:
            return 409, "withdrawn"
        return self._accept(day, 200, kind="withdraw", aid=aid)

    def exploited(self, aid, day, since=None):
        if aid not in self.advisories:
            return 404, "not_found"
        if day < self.day:
            return 409, "stale_time"
        adv = self.advisories[aid]
        if adv["withdrawn"]:
            return 409, "withdrawn"
        if adv["exploited"] is not None:
            return 409, "already_exploited"
        if since is not None and since < adv["published"]:
            return 409, "before_publication"
        return self._accept(day, 200, kind="exploited", aid=aid, since=since)

    def scan(self, d, packages, day):
        if d not in self.deployments:
            return 404, "not_found"
        if self._stale(day, late=True):
            return 409, "stale_time"
        if any(self.same_release(key_of(p), v) is None for p, v in packages.items()):
            return 409, "unknown_release"
        return self._accept(day, 200, kind="scan", d=d,
                            packages={key_of(p): v for p, v in packages.items()})

    def change(self, d, day, criticality=None, windows=None):
        if d not in self.deployments:
            return 404, "not_found"
        if day < self.day:
            return 409, "stale_time"
        return self._accept(day, 200, kind="change", d=d, crit=criticality, windows=windows)

    def accept(self, d, a, until, day, team=None):
        """An acceptance (D-25: stale first, then 404, then not_exposed)."""
        if day < self.day:
            return 409, "stale_time"
        dep = self.deployments.get(d)
        if dep is None or (team is not None and dep["team"] != team):
            return 404, "not_found"
        if (d, a) not in self._view["open"]:
            return 409, "not_exposed"
        self.acceptances.append({"pos": len(self.log), "d": d, "a": a, "from": day, "until": until})
        return self._accept(day, 201, kind="acceptance")

    # -- rule 4 does not count what is accepted on the plan's day -----------------------
    def accepted_on(self, d, a, day, acceptances=None):
        rows = self.acceptances if acceptances is None else acceptances
        return [x["until"] for x in rows if x["d"] == d and x["a"] == a
                and x["from"] <= day <= x["until"]]

    def check_plan(self, day, slots, upgrades, mode="both"):
        full = self.open
        self.open = {k: v for k, v in full.items() if not self.accepted_on(*k, day)}
        try:
            super().check_plan(day, slots, upgrades, mode)
        finally:
            self.open = full

    # -- expected reads -------------------------------------------------------------------
    def rows(self, as_of=None, known=None):
        v = self.view(as_of, known)
        day = v["day"]
        out = {}
        for (d, a), exposure in v["open"].items():
            adv, dep = v["advisories"][a], v["deployments"][d]
            until = max(self.accepted_on(d, a, day, v["acceptances"]), default=None)
            exploited = adv["exploited_day"] is not None and adv["exploited_day"] <= day
            overdue = day > exposure["fix_by"] and until is None
            out[(d, a)] = {
                "deployment_id": d, "advisory_id": a, "ecosystem": adv["key"][0],
                "package": adv["key"][1], "version": dep["packages"][adv["key"]],
                "via": self.via_of(dep["packages"])[adv["key"]], "opened_day": exposure["opened"],
                "fix_by": exposure["fix_by"], "exploited": exploited, "overdue": overdue,
                "accepted_until": until, "_crit": dep["crit"], "_sev": adv["severity"]}
        return out

    def exposure_list(self, team=None, ecosystem=None, as_of=None, known=None):
        v = self.view(as_of, known)
        rows = self.rows(as_of, known)
        return [{k: x for k, x in row.items() if not k.startswith("_")}
                for (d, _), row in sorted(rows.items())
                if (team is None or v["deployments"][d]["team"] == team)
                and (ecosystem is None or row["ecosystem"] == ecosystem)]

    def summary(self, as_of=None, known=None):
        rows = list(self.rows(as_of, known).values())
        day = self.day if as_of is None else as_of
        return {"day": day, "open_exposures": len(rows),
                "overdue": sum(r["overdue"] for r in rows),
                "exploited_open": sum(r["exploited"] for r in rows),
                "risk": sum(0 if r["accepted_until"] is not None else
                            r["_crit"] * r["_sev"] * (10 if r["exploited"] else 1)
                            * (5 if r["overdue"] else 1) for r in rows)}

    def deployment(self, d, as_of=None):
        v = self.view(as_of)
        dep = v["deployments"][d]
        return {"deployment_id": d, "team_id": dep["team"], "criticality": dep["crit"],
                "windows": dep["windows"],
                "packages": [{"ecosystem": e, "package": p, "version": ver}
                             for (e, p), ver in sorted(dep["packages"].items())],
                "last_scan_day": dep["last_scan"]}

    def advisory_record(self, aid, as_of=None):
        adv = self.view()["advisories"][aid]
        return {"advisory_id": aid, "ecosystem": adv["key"][0], "package": adv["key"][1],
                "ranges": [{"introduced": a, "fixed": b} for a, b in adv["ranges"]],
                "severity": adv["severity"], "likelihood": adv["likelihood"],
                "published_day": adv["published"], "exploited_day": adv["exploited_day"],
                "amended_day": adv["amended"], "withdrawn_day": adv["withdrawn_day"]}

    def via_of(self, running):
        edges = {k: [q for q, _ in self.requirements(k, v) if q in running]
                 for k, v in running.items()}
        required = {q for found in edges.values() for q in found}
        out = {k: set() for k in running}
        for top in running:
            if top in required:
                continue
            todo, seen = [top], {top}
            while todo:
                k = todo.pop()
                out[k].add(top[1])
                for q in edges[k]:
                    if q not in seen:
                        seen.add(q)
                        todo.append(q)
        return {k: sorted(names) for k, names in out.items()}

    def via(self, d):
        return self.via_of(self.deployments[d]["packages"])
