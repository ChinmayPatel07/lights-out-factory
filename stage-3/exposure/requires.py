"""Rule 3 of stage 3 as bit-mask tables, and the search for the upgrades it lets a plan add.

A release may require other packages of its ecosystem to run inside ranges. After the upgrades
planned for one deployment are carried out together, every requirement of an upgraded package
and every requirement on an upgraded package must hold; requirements between packages that
stay as they are are not looked at. This module answers, for one deployment:

* `allowed`: which releases a package may move to alone;
* `violates`: whether a given set of moves leaves a requirement broken (the rule, read directly);
* `closing`: a set of moves, among those rule 3 allows to be added to the moves already planned
  for the deployment, that moves one package to one of a set of releases, within a slot budget.

The search is exact: a package moves at most once, every requirement a move leaves broken is
repaired by moving the required package inside its range or the requiring one to another
release, so every set that rule 3 allows is reached; a node budget bounds the work, and the
caller is told when it ran out. Releases of a package are numbered by their place in its
ascending list of installable releases; a set of releases of one package is an integer mask
(bit i: release i), with one more bit, at position n, for "stays as it is". Every table is
read from the releases and requirements themselves and kept while those are unchanged.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Mapping

from .model import Package, Range, shares_slots
from .versions import VersionKey

EMPTY: Mapping = {}


def span(low: int, high: int) -> int:
    """The mask of release numbers low .. high - 1."""
    return ((1 << high) - 1) & ~((1 << low) - 1) if low < high else 0


class Pkg:
    """One package's installable releases and what each release (and each yanked or unknown
    running version) requires."""
    __slots__ = ("package", "releases", "n", "full", "index", "reqs", "stamp", "forward",
                 "ranges", "byversion", "needs")

    def __init__(self, package: Package, releases: tuple, reqs: Mapping, stamp: int):
        self.package, self.releases, self.reqs, self.stamp = package, releases, reqs, stamp
        self.n = len(releases)
        self.full = (1 << self.n) - 1
        self.index = {v: i for i, v in enumerate(releases)}
        forward = set()
        for found in reqs.values():
            forward.update(r.package for r in found)
        self.forward = frozenset(forward)
        self.byversion: dict[VersionKey, dict[Package, Range]] = {}
        self.ranges = [self.of(v) for v in releases]        # per release: package -> range
        self.needs = [frozenset(found) for found in self.ranges]

    def of(self, version: VersionKey) -> dict[Package, Range]:
        """What this version requires, by package (a version never released requires nothing)."""
        found = self.byversion.get(version)
        if found is None:
            found = self.byversion[version] = {r.package: r.range
                                               for r in self.reqs.get(version, ())}
        return found

    def within(self, bounds: Range) -> int:
        """The mask of the releases inside `bounds`."""
        low = 0 if bounds.introduced is None else bisect_left(self.releases, bounds.introduced)
        high = self.n if bounds.fixed is None else bisect_left(self.releases, bounds.fixed)
        return span(low, high)

    def first(self, running: VersionKey) -> int:
        """The number of the first release newer than `running`."""
        return bisect_right(self.releases, running)


class Edge:
    """What the releases of one package require of another: `accepts[i]` is the mask of the
    releases of the other that release i accepts (all of them when it requires nothing of it),
    `accepted[j]` the mask of releases of this one that accept release j of the other."""
    __slots__ = ("accepts", "accepted")

    def __init__(self, user: Pkg, used: Pkg):
        accepts = []
        for found in user.ranges:
            bounds = found.get(used.package)
            accepts.append(used.full if bounds is None else used.within(bounds))
        accepted = [0] * used.n
        for i, mask in enumerate(accepts):
            bit = 1 << i
            while mask:
                low = mask & -mask
                accepted[low.bit_length() - 1] |= bit
                mask ^= low
        self.accepts, self.accepted = accepts, accepted


class Rules:
    """The requirements of every package, as tables; `sync` brings them up to a PlanInput."""

    def __init__(self) -> None:
        self.pk: dict[Package, Pkg] = {}
        self.backward: dict[Package, set[Package]] = {}     # package -> packages that require it
        self.stamp = 0              # grows when any package's releases or requirements change
        self.epoch: dict[Package, int] = {}     # package -> stamp when it or a tie of it changed
        self._count = 0
        self._edges: dict[tuple[Package, Package], tuple[int, int, Edge | None]] = {}
        self._pairs: dict[tuple[Package, Package], tuple[int, int, list[int]]] = {}
        self._columns: dict[tuple, tuple[int, int, int]] = {}
        self._tables: dict[tuple, tuple[int, int, list[int]]] = {}
        self._rows: dict[tuple, tuple[int, int, int]] = {}
        self._present: dict[tuple, int] = {}
        self._near: dict[Package, tuple[Package, ...]] = {}
        self._empty: dict[Package, Pkg] = {}

    # ---- reading the input -----------------------------------------------------------------

    def sync(self, releases: Mapping, requirements: Mapping) -> bool:
        """Keep the tables of the packages whose releases and requirements are as they were;
        whether any package's were not."""
        changed: list[Package] = []
        touched: set[Package] = set()
        for package, found in releases.items():
            reqs = requirements.get(package, EMPTY)
            old = self.pk.get(package)
            if old is not None:
                if old.releases is found or old.releases == found:
                    if old.reqs is reqs or old.reqs == reqs:
                        continue
            self._count += 1
            new = Pkg(package, tuple(found), reqs, self._count)
            touched.add(package)
            touched.update(self.backward.get(package, ()))
            if old is not None:
                touched.update(old.forward)
                for needed in old.forward:
                    self.backward[needed].discard(package)
            touched.update(new.forward)
            for needed in new.forward:
                self.backward.setdefault(needed, set()).add(package)
            self.pk[package] = new
            changed.append(package)
        if changed:
            self.stamp += 1
            self._near.clear()
            for package in touched:
                self.epoch[package] = self.stamp
        return bool(changed)

    def info(self, package: Package) -> Pkg:
        found = self.pk.get(package)
        if found is None:       # nothing of it is installable (or it is unknown)
            found = self._empty.get(package)
            if found is None:
                found = self._empty[package] = Pkg(package, (), EMPTY, -1)
        return found

    def near(self, package: Package) -> tuple[Package, ...]:
        """The packages some release of it requires, and those some release of which requires it,
        in order."""
        found = self._near.get(package)
        if found is None:
            found = self._near[package] = tuple(sorted(
                self.info(package).forward | self.backward.get(package, set())))
        return found

    def component(self, running: Mapping, package: Package) -> frozenset[Package]:
        """The packages of `running` tied to `package`, through any release's requirements."""
        seen = {package}
        order = [package]
        for one in order:
            for q in self.near(one):
                if q in running and q not in seen:
                    seen.add(q)
                    order.append(q)
        return frozenset(seen)

    # ---- tables ----------------------------------------------------------------------------

    def edge(self, user: Package, used: Package) -> Edge | None:
        """What `user`'s releases require of `used`; None when they never do."""
        a, b = self.info(user), self.info(used)
        if used not in a.forward:
            return None
        found = self._edges.get((user, used))
        if found is None or found[0] != a.stamp or found[1] != b.stamp:
            found = self._edges[user, used] = (a.stamp, b.stamp, Edge(a, b))
        return found[2]

    def pair(self, k: Package, q: Package) -> list[int]:
        """Per release i of k: the mask of the releases of q that can run with it, both ways."""
        a, b = self.info(k), self.info(q)
        found = self._pairs.get((k, q))
        if found is None or found[0] != a.stamp or found[1] != b.stamp:
            first, second = self.edge(k, q), self.edge(q, k)
            masks = []
            for i in range(a.n):
                mask = first.accepts[i] if first else b.full
                if second:
                    mask &= second.accepted[i]
                masks.append(mask)
            found = self._pairs[k, q] = (a.stamp, b.stamp, masks)
        return found[2]

    def column(self, k: Package, q: Package, running: VersionKey) -> int:
        """The mask of the releases of k that can run beside q as it is, at `running`."""
        a, b = self.info(k), self.info(q)
        found = self._columns.get((k, q, running))
        if found is None or found[0] != a.stamp or found[1] != b.stamp:
            there = b.of(running).get(k)
            mask = a.full if there is None else a.within(there)
            edge = self.edge(k, q)
            if edge is not None:
                at = b.index.get(running)
                if at is not None:      # one of its releases: which of k's releases accept it
                    mask &= edge.accepted[at]
                else:                   # yanked, or unknown
                    for i, needs in enumerate(a.ranges):
                        bounds = needs.get(q)
                        if bounds is not None and not bounds.contains(running):
                            mask &= ~(1 << i)
            found = self._columns[k, q, running] = (a.stamp, b.stamp, mask)
        return found[2]

    def table(self, k: Package, q: Package, running_q: VersionKey) -> list[int]:
        """Per release i of k: the mask of q's values (releases, and bit n for staying where it
        runs, `running_q`) that can go with k moved to release i."""
        a, b = self.info(k), self.info(q)
        found = self._tables.get((k, q, running_q))
        if found is None or found[0] != a.stamp or found[1] != b.stamp:
            column = self.column(k, q, running_q)
            stay = 1 << b.n
            masks = self.pair(k, q) if (q in a.forward or k in b.forward) else [b.full] * a.n
            found = self._tables[k, q, running_q] = (a.stamp, b.stamp, [
                mask | stay if column >> i & 1 else mask for i, mask in enumerate(masks)])
        return found[2]

    def present(self, package: Package, there: Mapping) -> int:
        """The mask of releases whose requirements name only packages found in `there`."""
        a = self.info(package)
        names = frozenset(q for q in a.forward if q in there)
        key = (package, names)
        found = self._present.get(key)
        if found is None or found[0] != a.stamp:
            mask = 0
            for i, needs in enumerate(a.needs):
                if needs <= names:
                    mask |= 1 << i
            found = self._present[key] = (a.stamp, mask)
        return found[1]

    # ---- rule 3 ----------------------------------------------------------------------------

    def allowed(self, running: Mapping, package: Package) -> int:
        """The mask of releases newer than the one running that rule 3 lets `package` move to
        with nothing else moving."""
        a = self.info(package)
        here = running[package]
        mask = a.full >> a.first(here) << a.first(here)
        if not a.n or not mask:
            return 0
        if a.forward:
            mask &= self.present(package, running)
        for q in self.near(package):
            if mask and q in running:
                mask &= self.column(package, q, running[q])
        return mask

    def violates(self, running: Mapping, moved: Mapping[Package, VersionKey]) -> bool:
        """Whether, with `moved` (package -> version) carried out together, a requirement of or
        on a moved package fails: rule 3's third sentence, read directly."""
        for package, version in moved.items():
            for q, bounds in self.info(package).of(version).items():
                there = moved.get(q, running.get(q))
                if there is None or not bounds.contains(there):
                    return True
            for user in self.backward.get(package, ()):
                if user in running and user not in moved:
                    bounds = self.info(user).of(running[user]).get(package)
                    if bounds is not None and not bounds.contains(version):
                        return True
        return False

    def violates_with(self, running: Mapping, moved: Mapping[Package, VersionKey],
                      package: Package, version: VersionKey) -> bool:
        """`violates(running, {**moved, package: version})` for a `moved` that does not violate
        and does not move `package`: only what a requirement of or on `package` reaches is
        looked at, not every move again."""
        for q, bounds in self.info(package).of(version).items():
            there = version if q == package else moved.get(q, running.get(q))
            if there is None or not bounds.contains(there):
                return True
        for user in self.backward.get(package, ()):
            if user == package:
                continue            # its own requirements are read above, at `version`
            if user in moved:
                bounds = self.info(user).of(moved[user]).get(package)
            elif user in running:
                bounds = self.info(user).of(running[user]).get(package)
            else:
                continue
            if bounds is not None and not bounds.contains(version):
                return True
        return False

    # ---- the search ------------------------------------------------------------------------

    def closing(self, running: Mapping, fixed: Mapping[Package, VersionKey], target: Package,
                targets: int, bought: Mapping, limit: int,
                nodes: list[int]) -> dict[Package, VersionKey] | None:
        """A set of moves that rule 3 lets join `fixed` (the deployment's moves already
        planned), moving `target` to one of the releases in the mask `targets` and moving no
        package of `fixed` again, and taking at most `limit` slots more: a move of a plain
        package takes one, a move of another to a release not in `bought` (package -> the
        versions the plan takes) takes one. Searches at most `nodes[0]` nodes (each takes one
        off), newer releases first. None if there is no such set, or the budget ran out (then
        `nodes[0]` is below 0)."""
        variables: dict[Package, int] = {}      # package -> its domain mask
        stay: dict[Package, int] = {}           # package -> the bit of staying as it is
        fixed_at: dict[Package, int] = {}
        order = [target]
        seen = {target}
        for package in order:
            for q in self.near(package):
                if q in running and q not in seen:
                    seen.add(q)
                    if q not in fixed:
                        order.append(q)
        for package in seen:
            a = self.info(package)
            if package in fixed:
                version = fixed[package]
                if version not in a.index:
                    return None
                fixed_at[package] = a.index[version]
                variables[package] = 1 << a.index[version]
                stay[package] = 1 << a.n
                continue
            first = a.first(running[package])
            mask = a.full >> first << first
            if a.forward:
                mask &= self.present(package, running)
            stay[package] = 1 << a.n
            variables[package] = (mask & targets) if package == target else (mask | stay[package])
        if not variables[target]:
            return None
        # What the moves already planned allow of the rest.
        for package, i in fixed_at.items():
            if package not in seen:
                continue
            for q in self.near(package):
                if q in variables and q not in fixed_at:
                    variables[q] &= self.rows_of(package, i, q, running[q])
                    if not variables[q]:
                        return None
        solution = self._search(running, variables, stay, fixed_at, bought, limit, nodes)
        if solution is None:
            return None
        return {package: self.info(package).releases[i] for package, i in solution.items()}

    def rows_of(self, k: Package, i: int, q: Package, running_q: VersionKey) -> int:
        """With k moved to release i: the mask of q's values (releases, and bit n for staying
        where it runs, `running_q`) that can go with it."""
        return self.table(k, q, running_q)[i]

    def _search(self, running, variables, stay, fixed_at, bought, limit, nodes):
        """Assign every package that cannot stay as it is, within `limit` slots; the moves,
        package -> release."""
        nodes[0] -= 1
        if nodes[0] < 0:
            return None
        best = None
        for k, mask in variables.items():
            if not mask & stay[k] and k not in fixed_at:
                found = mask.bit_count(), k
                if best is None or found < best:
                    best = found
        if best is None:
            return {}
        package = best[1]
        a = self.info(package)
        mask = variables[package] & a.full
        values = []
        while mask:
            i = mask.bit_length() - 1       # newer releases first
            values.append(i)
            mask ^= 1 << i
        taken = bought.get(package, ()) if shares_slots(package) else ()
        if taken:
            values.sort(key=lambda i: a.releases[i] not in taken)
        tables = [(q, self.table(package, q, running[q])) for q in self.near(package)
                  if q in variables]
        tried = set()
        for i in values:
            price = 0 if a.releases[i] in taken else 1
            if price > limit:
                continue
            narrowed = {}
            signature = []
            for q, table in tables:
                kept = variables[q] & table[i]
                if not kept:
                    break
                narrowed[q] = kept
                signature.append(kept)
            else:
                signature = tuple(signature)
                if signature in tried:
                    continue
                tried.add(signature)
                inner = {**variables, **narrowed, package: 1 << i}
                found = self._search(running, inner, stay, {**fixed_at, package: i}, bought,
                                     limit - price, nodes)
                if found is not None:
                    found[package] = i
                    return found
                if nodes[0] < 0:
                    return None
        return None
