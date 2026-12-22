"""Independent reference model of stages 1 to 3, used to predict every answer."""
import bisect
import copy
import itertools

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
        self.requires = {}      # (key, version as released) -> [(key, (introduced, fixed))]
        self.past = {}          # accepted day -> what stood at its end
        self._remember()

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
        self._remember()
        return status, None

    def _remember(self):
        rows = {}
        for (d, a), (opened, fix_by) in self.open.items():
            dep, adv = self.deployments[d], self.advisories[a]
            rows[(d, a)] = {"deployment_id": d, "advisory_id": a, "ecosystem": adv["key"][0],
                            "package": adv["key"][1], "version": dep["packages"][adv["key"]],
                            "via": self.via(d)[adv["key"]], "opened_day": opened,
                            "fix_by": fix_by, "exploited": adv["exploited"] is not None}
        self.past[self.day] = copy.deepcopy((
            rows, {d: self._record(d) for d in self.deployments},
            {a: adv["severity"] for a, adv in self.advisories.items()}))

    def _at(self, as_of):
        days = sorted(self.past)
        return self.past[days[bisect.bisect_right(days, as_of) - 1]]

    def requirements(self, key, version):
        """What the release that `version` is the same version as requires."""
        return self.requires.get((key, self.same_release(key, version)), [])

    def via(self, d):
        """Package -> the names of the top-level packages that reach it (§ "Top-level packages")."""
        running = self.deployments[d]["packages"]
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

    # Each mutator returns (status, error code).
    def release(self, package, version, day, requires=()):
        key = key_of(package)
        if day < self.day:
            return 409, "stale_time"
        if self.same_release(key, version) is not None:
            return 409, "already_released"
        self.releases.setdefault(key, []).append(version)
        self.requires[(key, version)] = [((key[0], name), (a, b)) for name, a, b in requires]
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

    def broken(self, d, moves):
        """Rule 3's third sentence: a requirement of or on a moved package that does not hold
        once `moves` ({key: version}) are carried out together on `d`; None when all hold."""
        running = {**self.deployments[d]["packages"], **moves}
        for k, v in running.items():
            for q, wanted in self.requirements(k, v):
                if (k in moves or q in moves) and not (
                        q in running and inside(q[0], running[q], [wanted])):
                    return k, v, q, wanted
        return None

    @staticmethod
    def cost(pairs):
        """Slots for [(key, version as released)]."""
        return (sum(k[0] == "plain" for k, _ in pairs)
                + len({(k, v) for k, v in pairs if k[0] != "plain"}))

    def check_plan(self, day, slots, upgrades, mode="both"):
        """Rules 3 and 4 as stage 3 has them. Rule 4 by trying every set of one deployment
        ("exhaustive"), or by mending broken requirements as world_3 does, which is exact and
        scales to rings ("mend"); "both" runs both and requires them to agree."""
        moves, pairs = {}, []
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
            assert key not in moves.setdefault(d, {}), f"{u}: second upgrade of this pair"
            moves[d][key] = released
            pairs.append((key, released))
        for d, moved in moves.items():
            broken = self.broken(d, moved)
            assert broken is None, f"rule 3: {d} upgrades {moved} leave {broken}"
        used = self.cost(pairs)
        assert used <= slots, f"{used} slots used of {slots}"
        if used < slots:
            for d, a in self.open:
                args = (d, a, day, moves.get(d, {}), pairs, slots)
                found = {}
                if mode in ("exhaustive", "both"):
                    found["exhaustive"] = self.closing_set(*args)
                if mode in ("mend", "both"):
                    found["mend"] = self.closing_set_mend(*args)
                if mode == "both":
                    assert (found["exhaustive"] is None) == (found["mend"] is None), \
                        f"my two searches disagree about {d} {a}: {found}"
                extra = next(iter(found.values()))
                assert extra is None, (f"rule 4: {used}/{slots} used but {d} could add {extra} "
                                       f"to close {a}; plan has {moves.get(d, {})}")

    def closing_set(self, d, a, day, moved, pairs, slots):
        """A set of upgrades of `d` that rule 3 lets join the plan and that closes `a`, by
        exhaustion; None if there is none."""
        dep, adv = self.deployments[d], self.advisories[a]
        key = adv["key"]
        if day % 7 not in dep["windows"] or self.frozen(d, day) or key in moved:
            return None
        closers = [v for v in self.targets(key, dep["packages"][key])
                   if not inside(key[0], v, adv["ranges"])]
        if not closers:
            return None
        others = [k for k in dep["packages"] if k != key and k not in moved and k in self.releases]
        options = [[None, *self.targets(k, dep["packages"][k])] for k in others]
        for first in closers:
            for choice in itertools.product(*options):
                extra = {key: first, **{k: v for k, v in zip(others, choice) if v is not None}}
                if (self.cost(pairs + list(extra.items())) <= slots
                        and self.broken(d, {**moved, **extra}) is None):
                    return extra
        return None

    def closing_set_mend(self, d, a, day, moved, pairs, slots):
        """The same question by mending: a requirement left broken is mended by moving the
        required package into its range or the requiring one to a newer release, each package
        once; a solution's packages are always among those choices."""
        dep, adv = self.deployments[d], self.advisories[a]
        key = adv["key"]
        if day % 7 not in dep["windows"] or self.frozen(d, day) or key in moved:
            return None
        running, seen = dep["packages"], set()

        def newer(k):
            return [v for v in self.targets(k, running[k]) if k in running and k not in moved]

        def search(chosen):
            token = frozenset(chosen.items())
            if token in seen:
                return None
            seen.add(token)
            if self.cost(pairs + list(chosen.items())) > slots:
                return None
            problem = self.broken(d, {**moved, **chosen})
            if problem is None:
                return dict(chosen)
            holder, _, needed, wanted = problem
            options = [(needed, v) for v in newer(needed) if needed not in chosen
                       and inside(needed[0], v, [wanted])] if needed in running else []
            options += [(holder, v) for v in newer(holder) if holder not in chosen]
            for k, v in options:
                found = search({**chosen, k: v})
                if found:
                    return found
            return None

        for first in self.targets(key, running[key]):
            if not inside(key[0], first, adv["ranges"]):
                found = search({key: first})
                if found:
                    return found
        return None

    # -- expected reads ----------------------------------------------------
    def exposure_list(self, team=None, ecosystem=None, as_of=None):
        day = self.day if as_of is None else as_of
        rows, records, _ = self._at(day)
        return [{**row, "overdue": day > row["fix_by"]} for (d, _), row in sorted(rows.items())
                if (team is None or records[d]["team_id"] == team)
                and (ecosystem is None or row["ecosystem"] == ecosystem)]

    def summary(self, as_of=None):
        day = self.day if as_of is None else as_of
        _, records, severity = self._at(day)
        rows = self.exposure_list(as_of=day)
        return {"day": day, "open_exposures": len(rows),
                "overdue": sum(r["overdue"] for r in rows),
                "exploited_open": sum(r["exploited"] for r in rows),
                "risk": sum(records[r["deployment_id"]]["criticality"] * severity[r["advisory_id"]]
                            * (10 if r["exploited"] else 1) * (5 if r["overdue"] else 1)
                            for r in rows)}

    def _record(self, d):
        dep = self.deployments[d]
        return {"deployment_id": d, "team_id": dep["team"], "criticality": dep["crit"],
                "windows": dep["windows"],
                "packages": [{"ecosystem": e, "package": p, "version": v}
                             for (e, p), v in sorted(dep["packages"].items())],
                "last_scan_day": dep["last_scan"]}

    def deployment(self, d, as_of=None):
        return self._record(d) if as_of is None else self._at(as_of)[1][d]
