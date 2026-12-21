"""Independent reference model of stages 1 and 2, used to predict every answer."""
import v_versions as vv


def key_of(package):
    """"name" or "ecosystem/name" as (ecosystem, name)."""
    ecosystem, _, name = package.rpartition("/")
    return ecosystem or "plain", name


def inside(ecosystem, version, ranges):
    return any((a is None or vv.compare(ecosystem, version, a) >= 0)
               and (b is None or vv.compare(ecosystem, version, b) < 0) for a, b in ranges)


def fix_days(severity):
    return 7 if severity >= 90 else 30 if severity >= 70 else 90 if severity >= 40 else 180


class Oracle:
    def __init__(self, deployments):
        """deployments: [(deployment_id, team_id, criticality, windows)]"""
        self.day = 0
        self.deployments = {d: {"team": t, "crit": c, "windows": list(w), "packages": {},
                                "last_scan": None, "freezes": []} for d, t, c, w in deployments}
        self.releases = {}      # (ecosystem, name) -> [version as released]
        self.yanked = []        # (key, version as released)
        self.advisories = {}
        self.open = {}          # (deployment_id, advisory_id) -> (opened_day, fix_by)
        self.planned = set()

    def same_release(self, key, version):
        """The released spelling of this version, or None."""
        return next((r for r in self.releases.get(key, ())
                     if vv.compare(key[0], r, version) == 0), None)

    def _sync(self, day):
        for d, dep in self.deployments.items():
            for a, adv in self.advisories.items():
                running = dep["packages"].get(adv["key"])
                holds = running is not None and inside(adv["key"][0], running, adv["ranges"])
                if holds and (d, a) not in self.open:
                    self.open[(d, a)] = (day, day + fix_days(adv["severity"]))
                elif not holds:
                    self.open.pop((d, a), None)

    def _accept(self, day, status):
        self.day = day
        return status, None

    # Each mutator returns (status, error code).
    def release(self, package, version, day):
        key = key_of(package)
        if day < self.day:
            return 409, "stale_time"
        if self.same_release(key, version) is not None:
            return 409, "already_released"
        self.releases.setdefault(key, []).append(version)
        return self._accept(day, 201)

    def yank(self, package, version, day):
        key = key_of(package)
        if day < self.day:
            return 409, "stale_time"
        released = self.same_release(key, version)
        if released is None:
            return 409, "unknown_release"
        if (key, released) in self.yanked:
            return 409, "already_yanked"
        self.yanked.append((key, released))
        return self._accept(day, 200)

    def freeze(self, deployment_id, start, until, day, team):
        if day < self.day:
            return 409, "stale_time"
        dep = self.deployments.get(deployment_id)
        if dep is None or (team is not None and dep["team"] != team):
            return 404, "not_found"
        dep["freezes"].append((start, until))
        return self._accept(day, 201)

    def advisory(self, aid, package, ranges, severity, likelihood, day):
        if day < self.day:
            return 409, "stale_time"
        if aid in self.advisories:
            return 409, "already_exists"
        self.advisories[aid] = {"key": key_of(package), "ranges": ranges, "severity": severity,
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
        if any(self.same_release(key_of(p), v) is None for p, v in packages.items()):
            return 409, "unknown_release"
        self.deployments[d]["packages"] = {key_of(p): v for p, v in packages.items()}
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

    def frozen(self, d, day):
        return any(a <= day <= b for a, b in self.deployments[d]["freezes"])

    def targets(self, key, running):
        """Released, not yanked, newer than `running`."""
        return [v for v in self.releases[key]
                if (key, v) not in self.yanked and vv.compare(key[0], v, running) > 0]

    def check_plan(self, day, slots, upgrades):
        """Rules 3 and 4 of section 1 as stage 2 changes them."""
        used, groups, plain = set(), [], 0
        for u in upgrades:
            d, key, version = u["deployment_id"], (u["ecosystem"], u["package"]), u["version"]
            dep = self.deployments[d]
            assert day % 7 in dep["windows"], f"{u}: day {day} not in windows {dep['windows']}"
            assert not self.frozen(d, day), f"{u}: frozen {dep['freezes']} on {day}"
            assert key in dep["packages"], f"{u}: package not run"
            released = self.same_release(key, version)
            assert released is not None, f"{u}: not released"
            assert version == released, f"{u}: not written as released ({released}), D-16"
            assert (key, released) not in self.yanked, f"{u}: yanked"
            assert vv.compare(key[0], version, dep["packages"][key]) > 0, f"{u}: not newer"
            assert (d, key) not in used, f"{u}: second upgrade of this pair"
            used.add((d, key))
            if key[0] == "plain":
                plain += 1
            elif (key, released) not in groups:
                groups.append((key, released))
        cost = plain + len(groups)
        assert cost <= slots, f"{cost} slots used of {slots}"
        if cost < slots:
            for d, a in self.open:
                dep, adv = self.deployments[d], self.advisories[a]
                key = adv["key"]
                if day % 7 not in dep["windows"] or self.frozen(d, day) or (d, key) in used:
                    continue
                better = [v for v in self.targets(key, dep["packages"][key])
                          if not inside(key[0], v, adv["ranges"])]
                assert not better, (f"rule 4: {cost}/{slots} used but {d} {key} "
                                    f"could close {a} with {better}")

    # -- expected reads ----------------------------------------------------
    def exposure_list(self, team=None, ecosystem=None):
        out = []
        for (d, a), (opened, fix_by) in sorted(self.open.items()):
            dep, adv = self.deployments[d], self.advisories[a]
            if team is not None and dep["team"] != team:
                continue
            if ecosystem is not None and adv["key"][0] != ecosystem:
                continue
            out.append({"deployment_id": d, "advisory_id": a, "ecosystem": adv["key"][0],
                        "package": adv["key"][1], "version": dep["packages"][adv["key"]],
                        "opened_day": opened, "fix_by": fix_by,
                        "exploited": adv["exploited"] is not None, "overdue": self.day > fix_by})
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
                "packages": [{"ecosystem": e, "package": p, "version": v}
                             for (e, p), v in sorted(dep["packages"].items())],
                "last_scan_day": dep["last_scan"]}
