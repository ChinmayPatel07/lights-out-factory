"""Independent reference model of the specification, used to predict every answer."""


def ver(text):
    return tuple(int(x) for x in text.split("."))


def inside(version, ranges):
    v = ver(version)
    return any((a is None or v >= ver(a)) and (b is None or v < ver(b)) for a, b in ranges)


def fix_days(severity):
    return 7 if severity >= 90 else 30 if severity >= 70 else 90 if severity >= 40 else 180


class Oracle:
    def __init__(self, deployments):
        """deployments: [(deployment_id, team_id, criticality, windows)]"""
        self.day = 0
        self.deployments = {d: {"team": t, "crit": c, "windows": list(w), "packages": {},
                                "last_scan": None} for d, t, c, w in deployments}
        self.releases = {}
        self.advisories = {}
        self.open = {}  # (deployment_id, advisory_id) -> (opened_day, fix_by)
        self.planned = set()

    def _sync(self, day):
        """Open and close exposures after a change to what runs or to the advisories."""
        for d, dep in self.deployments.items():
            for a, adv in self.advisories.items():
                running = dep["packages"].get(adv["package"])
                holds = running is not None and inside(running, adv["ranges"])
                if holds and (d, a) not in self.open:
                    self.open[(d, a)] = (day, day + fix_days(adv["severity"]))
                elif not holds:
                    self.open.pop((d, a), None)

    def _accept(self, day, status):
        self.day = day
        return status, None

    # Each mutator returns (status, error code).
    def release(self, package, version, day):
        if day < self.day:
            return 409, "stale_time"
        if version in self.releases.get(package, ()):
            return 409, "already_released"
        self.releases.setdefault(package, set()).add(version)
        return self._accept(day, 201)

    def advisory(self, aid, package, ranges, severity, likelihood, day):
        if day < self.day:
            return 409, "stale_time"
        if aid in self.advisories:
            return 409, "already_exists"
        self.advisories[aid] = {"package": package, "ranges": ranges, "severity": severity,
                                "likelihood": likelihood, "published": day, "exploited": None}
        self._sync(day)
        return self._accept(day, 201)

    def exploited(self, aid, day):
        if aid not in self.advisories:
            return 404, "not_found"
        if day < self.day:
            return 409, "stale_time"
        if self.advisories[aid]["exploited"] is not None:
            return 409, "already_exploited"
        self.advisories[aid]["exploited"] = day
        return self._accept(day, 200)

    def scan(self, d, packages, day):
        if d not in self.deployments:
            return 404, "not_found"
        if day < self.day:
            return 409, "stale_time"
        if any(v not in self.releases.get(p, ()) for p, v in packages.items()):
            return 409, "unknown_release"
        self.deployments[d]["packages"] = dict(packages)
        self.deployments[d]["last_scan"] = day
        self._sync(day)
        return self._accept(day, 200)

    def change(self, d, day, criticality=None, windows=None):
        if d not in self.deployments:
            return 404, "not_found"
        if day < self.day:
            return 409, "stale_time"
        if criticality is not None:
            self.deployments[d]["crit"] = criticality
        if windows is not None:
            self.deployments[d]["windows"] = list(windows)
        return self._accept(day, 200)

    def plan_status(self, day):
        if day < self.day:
            return 409, "stale_time"
        if day in self.planned:
            return 409, "already_planned"
        self.planned.add(day)
        return self._accept(day, 201)

    def check_plan(self, day, slots, upgrades):
        """Rules 3 and 4 of section 1."""
        assert len(upgrades) <= slots, f"{len(upgrades)} upgrades for {slots} slots"
        used = set()
        for u in upgrades:
            d, package, version = u["deployment_id"], u["package"], u["version"]
            dep = self.deployments[d]
            assert day % 7 in dep["windows"], f"{u}: day {day} not in windows {dep['windows']}"
            assert package in dep["packages"], f"{u}: package not run"
            assert version in self.releases[package], f"{u}: not released"
            assert ver(version) > ver(dep["packages"][package]), f"{u}: not newer"
            assert (d, package) not in used, f"{u}: second upgrade of this pair"
            used.add((d, package))
        if len(upgrades) < slots:
            for d, a in self.open:
                dep, adv = self.deployments[d], self.advisories[a]
                package = adv["package"]
                if day % 7 not in dep["windows"] or (d, package) in used:
                    continue
                running = ver(dep["packages"][package])
                better = [v for v in self.releases[package]
                          if ver(v) > running and not inside(v, adv["ranges"])]
                assert not better, (f"rule 4: {len(upgrades)}/{slots} used but {d} {package} "
                                    f"could close {a} with {better}")

    # -- expected reads ----------------------------------------------------
    def exposure_list(self, team=None):
        out = []
        for (d, a), (opened, fix_by) in sorted(self.open.items()):
            dep, adv = self.deployments[d], self.advisories[a]
            if team is not None and dep["team"] != team:
                continue
            out.append({"deployment_id": d, "advisory_id": a, "package": adv["package"],
                        "version": dep["packages"][adv["package"]], "opened_day": opened,
                        "fix_by": fix_by, "exploited": adv["exploited"] is not None,
                        "overdue": self.day > fix_by})
        return out

    def summary(self):
        risk = 0
        for (d, a), (_, fix_by) in self.open.items():
            adv = self.advisories[a]
            risk += (self.deployments[d]["crit"] * adv["severity"]
                     * (10 if adv["exploited"] is not None else 1)
                     * (5 if self.day > fix_by else 1))
        rows = self.exposure_list()
        return {"day": self.day, "open_exposures": len(rows),
                "overdue": sum(r["overdue"] for r in rows),
                "exploited_open": sum(r["exploited"] for r in rows), "risk": risk}

    def deployment(self, d):
        dep = self.deployments[d]
        return {"deployment_id": d, "team_id": dep["team"], "criticality": dep["crit"],
                "windows": dep["windows"],
                "packages": [{"package": p, "version": v}
                             for p, v in sorted(dep["packages"].items())],
                "last_scan_day": dep["last_scan"]}
