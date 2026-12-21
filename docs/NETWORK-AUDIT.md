# Outbound network filtering per jail: audit, plan and what was built

Written on 2026-12-20 as a plan, before any code; implemented on the branch `network-filter` over the two following
days and merged into main. The sections up to "Still open" are the plan as it was agreed, kept as written; where the
code departs from it, the "Implemented so far" sections say so and are the reference. In short:

- Steps 1 to 5 of "Order of work" exist: the `openjail/net` image and the companion; the `internet`, `lan` and
  `host` openings, DNS and `net status`; `containers`, by name; the connection log and `net log`; `--net` and
  `--net-only`. Refused traffic is answered instead of dropped (its own section).
- Departures from the plan: no dedicated "link" network per container (the companion joins a network the target is
  already on); stale addresses are reported, not rewritten while the jail runs; the log is a file written by a
  listener that is the companion's main process, capped by size.
- All of it has run on rootful Docker 29 and rootless Podman 5.4 (Debian 13); each section says what was seen
  there. The user documentation is the README's "Network: closing outbound traffic".
- Left for a later batch (operator's decisions): openings while the jail runs, rules by domain name, deny by default
  without a table.

## Goal

Per jail (one container per project), decide what its agents can reach. The starting point is nothing; each line of
configuration opens one thing:

- the internet, all of it;
- the local network, all of it or some of it (by address, range and port);
- other containers, all of them or some of them (by name, optionally by port);
- services of the host itself, all or some (by port).

With a record of what was refused (and, if wanted, of what was allowed), usable for an audit.

## Today

openjail passes no network option: a jail is on the engine's default network, with a `host.docker.internal` alias
(`host_alias_args`). There is no configuration key.

| From the jail | Docker (default bridge) | Rootless Podman (user-mode network) |
|---|---|---|
| Internet | yes | yes |
| Local network | yes | yes |
| Host services on 127.0.0.1 only | no | no |
| Host services on all addresses or the bridge address | yes | yes (host alias) |
| Other containers | yes (same bridge) | no (a network per container) |

`openjail audit` reports it: R3 fails on Docker's default bridge, `+host` lists the host's reachable TCP ports.

## Decisions (operator, 2026-12-20)

1. **Default.** A `[network]` table means "nothing leaves, except what it lists". Without the table a jail keeps
   today's open network and openjail prints a warning; a later release makes deny the default for every jail.
2. **The LLM server** is reached as a container, by name. Its ports stay published on the host as today.
3. **Rules by domain name** come in a later batch. This one is addresses, ranges, ports and container names.
4. **Logs** are part of it: every new connection, refused or allowed, with a size cap.
5. **Containers openjail does not run** are never modified. Their address is looked up by name when the jail
   starts and the rule names that address (section "What each target means" for what happens when it changes).
6. **Command-line rules** can add to the table's rules or replace them: whoever starts the jail on the host is
   trusted.
7. **Openings while the jail runs** (`net allow`): later, not in the first version.
8. **A separate small image** for the companion (`openjail/net`), not the base image.

## Mechanism

One more container per running jail, the **companion**:

- It is started first, on the engine's network(s), with `CAP_NET_ADMIN` as its only capability, and loads an nftables
  ruleset into its own network namespace: an output chain with policy drop, loopback and replies to established
  connections accepted, then one accept rule per configured opening.
- The jail is started with `--network container:<companion>`: same namespace, same rules. The jail keeps
  `--cap-drop ALL` and `no-new-privileges`, so it can neither read nor change the rules, the routes or the interfaces.
- The companion then only sleeps (and runs the log listener, see "Logs"). It is the project's, labelled like the
  jail, started and stopped with it, never left behind (`stop`, `reload`, `gc`, `uninstall`, `list`).

Why this and not something else:

- Rules on the host (Docker's `DOCKER-USER` chain) need root and do not exist for rootless Podman.
- An HTTP proxy filters HTTP only, and an agent can ignore proxy variables unless nothing else leaves.
- A firewall set up inside the jail needs `CAP_NET_ADMIN` in the jail.
- An engine "internal" network is all or nothing.

What it costs: an idle container per running jail; `nftables` (and a log listener) in an image; everything that is
set per container on the network side moves to the companion, because the engines refuse it on a container that
joins another's namespace: published ports (`ports`, OpenChamber's), `--add-host`, the hostname, DNS options.

## Configuration

```toml
[network]                 # present, even empty: nothing leaves except what follows
internet   = false        # true: every address that is not private, link-local, loopback or this host's
lan        = false        # true (all private ranges), or a list: "192.168.1.0/24", "10.0.0.5:443", "10.0.0.0/8:22,443"
host       = false        # true, or a list of ports of services on this host: [11435, "8000-8100"]
containers = false        # true, or a list: "openjail-llm", "openjail-llm:11435", "some-db:5432"
log        = "all"        # "all" (default: every new connection, refused or allowed), "refused", "off"
log_max_mib = 16          # size cap of the log on disk; the oldest lines go first
```

- A value is `false`, `true` or a list: "all or part" for each target with one key each.
- Ports: `host:port`, `host:port,port`, `host:first-last`; TCP unless `/udp` follows (`"10.0.0.53:53/udp"`).
- `lan = true` means 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 (minus this host's own addresses and
  the engine's networks, which are `host` and `containers`), and their IPv6 counterparts (fc00::/7, fe80::/10).
- `internet = true` is everything else. It does not include the local network.
- DNS: the resolver the engine gives the container is opened (port 53 only) when `internet` is true or a rule needs
  names; otherwise closed. Names in rules are container names only (decision 3).
- IPv6 is closed unless `internet` is true or a rule names an IPv6 range.
- The same on the command line, for one start: `--net internet`, `--net lan=10.0.0.5:443`, `--net containers=name`
  (repeatable) add to the table's rules; `--net-only` with the same values replaces the table (`--net-only none`:
  nothing leaves). The effective rules are what `info`, `net status` and the fingerprint show, so a jail started
  with other rules than the running one says "reload".
- No table: today's network, and a warning at start (once per container creation) that names this section.

openjail derives nothing from the agents' provider configuration. `doctor` says which rule a configured provider
needs ("the provider at http://openjail-llm:11435 is not reachable: add \"openjail-llm:11435\" to containers").

## What each target means, precisely

- **host**: this host's addresses as seen from the jail (the bridge gateway under Docker, the host alias under Podman).
  Only services that listen there are concerned; a service on 127.0.0.1 is never reachable.
- **containers**: by name. Two ways to enforce it, used together:
  - for containers openjail runs itself (the LLM server, later others): a small dedicated network joined by that
    container and by the jail's companion (a "link"), and a rule for that network. It survives a restart of either
    side and gives name resolution.
  - for any other container: its address is looked up when the jail starts, and the rule names that address.
    openjail does not attach or change that container. The engines give addresses in start order from the
    network's range and do not keep them across a restart, so after that container restarts the rule can point at
    nothing, or at another container that took the address. openjail looks the name up again each time a command
    touches the jail (attach, `net status`, `doctor`) and rewrites the rule in the companion, without a restart;
    between two commands the rule can be stale. A container started with a fixed address (`--ip` on a network of
    its own) does not have the problem, and `net status` says which rules rest on a looked-up address.
  - names are resolved by the engine only on networks created by the user (Docker's embedded resolver; Podman's
    per-network resolver). On Docker's default bridge there is no resolution by name at all: the lookup above is an
    `inspect`, and the jail must be given the address (an entry in the companion's `/etc/hosts`).
  - `containers = true`: every container on the jail's networks.
- **Under rootless Podman** containers do not see each other today. Links make them reachable for the first time,
  which also gives Podman-only hosts a way to the LLM server (a known gap).

## Logs

- A rule can hand a packet to a listener in the same namespace (an nflog group) instead of the kernel log, which a
  container cannot read. The companion runs the listener and appends one line per event to
  `<data>/<hash>/net/connections.log` on the host: time, refused or allowed, protocol, destination address and port,
  the rule that matched. No payload.
- The file is mounted into the companion only: the jail can neither read nor alter it.
- `log = "all"` (the default) records every new connection, refused or allowed: one line per connection, not per
  packet. `"refused"` keeps only the attempts that were dropped.
- Size cap (`log_max_mib`): at half the cap the file is renamed to `connections.log.1` (replacing the previous one)
  and a new one started, so the two together stay under the cap.
- Not in the log: which agent of the jail made the connection (same namespace, same uid), and the domain name (the
  firewall sees addresses; a DNS forwarder in the companion could add names later, and is the natural base for
  rules by domain).
- `gc --days` leaves these files alone; `uninstall` removes them with the rest.

## Commands and reporting

- `openjail net status`: the effective rules with their packet counters, the refused-packet count, the links and
  whether each named container was found.
- `openjail net log [-f] [-n N]`: the connection log.
- `info` (text and `--json`): the `[network]` table as understood, or "open (no [network] table)".
- `audit`: R3 passes with a per-jail namespace and names the openings; a new INFO line for the log (on, where); the
  `+host` line lists only the host ports the rules open.
- `doctor`: a provider that the rules do not let through is reported as such, with the rule to add; a named
  container that does not exist; nftables missing from the image.
- `list`: the companion is listed with role `net` and no agent; the commands that pick "the project's container"
  never pick it.

## What changes in the existing code

Function names are those of `openjail` at main `6a6fe5d`.

- `run_args`: with a `[network]` table, the jail gets `--network container:<companion>` and loses `-p`
  (`port_args`, `chamber_run_args`), `--add-host` (`host_alias_args`) and any hostname or DNS option, which go to the
  companion's `run`. Without the table: unchanged.
- `start_server`: companion first (create, load rules, start the listener), then the jail. A failure to load the
  rules stops the start: a jail is never started open by accident.
- `cmd_stop`, `cmd_reload`, `stop_legacy`, `project_containers`, `labelled`, `cmd_list`, `gc_all`, `cmd_uninstall`:
  know the companion (label `openjail.role=net`).
- `fingerprint`: covers the effective rules (table and command line), so a change says "reload".
- `openjail web` (the opencode service on the container's bridge address): the address is the companion's.
- `gateway_ip`, `doctor_in`, the provider checks: ask the companion's namespace.
- The LLM server (`openjail llm up`): creates and joins the link network; `bind` and published ports unchanged.
- `check_toml_keys`/`check_toml_types`: the `[network]` table.
- Image: a new `openjail/net` (`net/Dockerfile`: the base image's Debian, `nftables`, the listener). `build` builds
  it with the others, `export`/`import` carry it, `gc --all`, `uninstall` and `--version`/`doctor` know it. Built
  from the same Debian base as the jail image, it shares that layer: on disk and in a bundle it costs its own
  layer only (estimated at a few MiB for nftables and a small listener, more if the listener needs Python; to be
  measured). The jail image gets nothing new, and the companion holds no agent, no credentials and no workspace.
- `other_engine_guard`, the trust check, credential deny rules, OpenChamber instances: unaffected.

## Not possible with this mechanism

- Rules per agent: opencode, Claude Code and Pi share the jail's namespace.
- Rules by domain (decision 3; needs a proxy or a DNS forwarder on top).
- Inbound filtering: published ports are a separate matter.
- Image builds (`openjail build`, a project `Dockerfile`): they use the engine's build network.
- Limits on volume or rate.

## Probe results

2026-12-20, a dev host: Debian 13, kernel 6.12, Docker 29.10 (rootful) and Podman 5.4 (rootless, netavark, pasta).
Every check passed on both engines: items 1 to 6 of the list below hold there. What the run also showed:

- **Docker's resolver.** The jail sees `nameserver 127.0.0.11` and still resolves names with everything closed
  (loopback is accepted). Docker redirects that address to its resolver with a NAT rule in the container's own
  namespace, ahead of the filter chain, so the rule that closes it must match the address (`ip daddr 127.0.0.11`),
  not port 53, and sit before the loopback rule.
- **Podman's resolver** is the network's gateway address (10.89.0.1 in the run), not loopback: the deny rule closes
  it, and a linked container is then not resolved by name either.
- **Names of allowed containers**, therefore: opening the engine's resolver would do it on both engines but also
  resolves every other name. Planned instead: openjail writes the allowed containers' names and addresses into the
  companion's `/etc/hosts` (shared with the jail) and rewrites them with the rules. Not tried yet.
- Under Docker the companion's namespace also holds the engine's own NAT table for that resolver. openjail's rules
  live in their own table (`inet openjail`) and never flush the ruleset.

Same day, a second host with Podman only (Debian 13, kernel 6.12, Podman 5.4 rootless, netavark, pasta): every
check passed, same findings as Podman above. On that host `nf_tables` was not among the loaded modules before the
run, and the rules loaded all the same: nothing has to be prepared on the host as root.

Not run yet: Debian 12 (Podman 4.3, slirp4netns), Docker 20.10, hosts without network access.

## Not verified (the probe checks the first six)

1. An nftables output chain with policy drop loads in a container that has only `CAP_NET_ADMIN`, under Docker and
   under rootless Podman (nf_tables in a network namespace owned by a user namespace; module loading on demand).
2. A container with openjail's flags joins that namespace and cannot read, flush or bypass the rules.
3. A rule added while the jail runs applies at once.
4. Counters; and nflog delivery to a listener in the companion (nfnetlink_log per namespace, rootless).
5. A port published on the companion reaches a service in the jail with outbound closed.
6. A running companion can join a second network; name resolution of a linked container from the jail; under
   rootless Podman, `--userns keep-id` (what openjail uses there) together with `--network container:`.
7. Docker 20.10 (the fallback on some hosts) behaves like current Docker for all of the above.
8. What `/etc/resolv.conf` and `/etc/hosts` the jail sees when it joins the companion, and whether openjail's own
   identity mounts (`/etc/passwd`, `/etc/group`) are unaffected.
9. Rootless Podman on Debian 12 (4.3, slirp4netns) against Debian 13 (5.x, pasta): bridge networks, port
   publishing and links.
10. The cost of the companion (memory, start time) and what happens to the jail when the companion dies
    (expected: the jail loses its network; openjail should then stop it).

## Probe

`tests/net/probe.sh` starts a companion, a jail and a listener per engine, with no openjail involved, and prints one
PASS/FAIL line per check (items 1 to 6 above). It needs a small image with `nft`, `tcpdump` and `python3`
(`tests/net/Dockerfile`).

    tests/net/probe.sh build                # on a host with network access (builds in every engine found)
    tests/net/probe.sh                      # every engine found; or: probe.sh run podman
    tests/net/probe.sh export probe.tar     # for a host without network access ...
    tests/net/probe.sh import probe.tar     # ... then there, and run

`EXTERNAL=IP:PORT` adds a check against an address outside the host; `KEEP=1` leaves the containers for a look. Run
it as the user who runs openjail, on each kind of host (rootless Podman, Docker, Docker 20.10), and keep the whole
output: the FAIL lines carry the engine's or the kernel's error. The script has not been run anywhere yet.

## Still open

- **Resolver on user networks.** Under Docker, a container on a user-created network reaches the engine's resolver
  on a loopback address (127.0.0.11), and that resolver forwards other names to the host's DNS from outside the
  namespace. With loopback accepted, a jail with nothing open could still resolve outside names, which is a small
  channel out. Expected fix: a rule that closes that address unless DNS is opened; the probe reports what it sees.
- **The listener**: `tcpdump` on the nflog group is what the probe uses; the real one is `net/netlog.py` (step 4).

Both are settled: the rules close 127.0.0.11 ahead of loopback unless DNS is opened and it is one of the resolvers
(seen closed under Docker on a user network, without telling which of the rule or the resolver refused), and the
listener is `net/netlog.py`.

## Implemented so far (step 1)

- `net/Dockerfile` and `openjail build` (image `openjail/net:latest`, label `openjail.net=1`); `export` carries it
  when it exists; `uninstall` removes it.
- `[network]` in `openjail.toml`: the table closes all outbound traffic. The four target keys accept `false` only
  and the log keys are refused: a key that asks for more than this version does is an error, never ignored.
- `net_up`: the companion (`<jail>-net`, labels `openjail.role=net` and `openjail.jail`) starts with the host alias
  and the published ports, the rules are loaded with `nft -f -`, then the jail starts with
  `--network container:<companion>`. Rules that do not load: the companion is removed and the jail not started.
- The rules: output chain, policy drop; the engine's resolver address closed first; loopback and replies accepted;
  a counter on what is refused.
- `stop`, `reload`, a failed start and the throwaway containers of `doctor` and `audit` remove the companion; one
  left behind by a jail that ended on its own is removed at the next start.
- `list` (role `net`), `info` (text and `--json`: `network`), shell completion, `web` (the companion's address),
  `audit` R3.
- `openjail claude`, and `run` or `join` with `--claude`, are refused when the table does not open the internet
  (always, for now), before any container is started.
- Not done in this step: the warning when there is no table (it waits for the openings: until then the table cuts
  the jail off from every model server, and a warning would push users towards it); `doctor` has no line for the
  network; no resource limits on the companion. `audit`: R3 reads the companion's rules (PASS when the chain is
  there with policy drop), but the checks that read the jail's own published ports and host alias see none, since
  both are the companion's.
- Checked against the fake engine only (`tests/cli/test_network.py`): the order and the content of what openjail
  asks of the engine. On a real engine: the probe's rules, not yet this code.

## Implemented so far (step 2)

- `[network]` keys: `internet` (bool), `lan` (bool, or a list of `ADDRESS[/BITS][:PORTS][/udp]` entries, IPv6 with
  ports in brackets) and `host` (bool, or a list of ports: numbers, `"first-last"`, `"22,443"`, `"53/udp"`). An empty
  list is `false`. Every bad value is an error naming the key with an example. `containers`, `log` and `log_max_mib`
  are still refused.
- Facts, read from the running companion before the rules load (`net_facts`): this host's addresses as the jail
  sees them (each network's `Gateway`/`IPv6Gateway`, what `getent hosts host.docker.internal host.containers.internal`
  prints, the host's own non-loopback addresses), the engine subnets the companion is on, and the nameservers of its
  `/etc/resolv.conf`. An `inspect` that fails stops the start (the companion is removed, no jail).
- The rules (`net_rules(cfg, facts)`, a pure function): engine resolver closed (unless it is a nameserver and
  `internet` is true); loopback; replies; DNS to the nameservers (`internet` only); the `host` accepts; the host's
  addresses closed; the engine's subnets closed; `lan`; `internet` (everything outside the private ranges); counted
  drop. Host and containers are closed before `lan` and `internet`, so those never open them. A rule whose set would be
  empty is left out (nft refuses `{ }`).
- `openjail net status`: the table's openings, the companion's `nft list table inet openjail` (counters) while the
  jail runs, a note when nothing runs or the jail has no companion (`openjail reload` applies the table). `--dry-run`
  prints the engine command.
- `info` (text and `--json`: `outbound` is `open`, `closed` or `filtered`, with the three keys), audit R3 and the
  `claude` refusal (`set internet = true`) say what the table opens. `openjail init` carries a commented example.
- First run on a real engine (rootless Podman 5.4 on its default network, no engine network at all): the host is
  found through the engine's alias (169.254.1.2 there), `host` ports, a `lan` entry, DNS and the internet over IPv4
  behave as configured. Two fixes came out of it: a companion without an engine network is not an inspect failure,
  and IPv6 neighbour discovery (ICMPv6 on the link) is accepted, since without it no IPv6 packet leaves at all.
  Also seen there: an empty table closes everything, DNS included; a published port answers from the host while
  outbound is closed; `stop` leaves no companion.
- Rootless Podman on a host that also has Docker: `host = [PORT]` reaches a service bound to the Docker bridge
  address, and nothing else. The jail has no engine network there, yet reaches Docker's containers by routing
  through the host: the subnets of the host's container bridges (docker0, br-*, read from the routing table) are
  closed with the engine's networks, ahead of `lan` and `internet`.
- Rootful Docker 29 as the jail's engine: the host is the bridge gateway, `host = [PORT]` opens that port only, the
  bridge's subnet is closed as "containers", no DNS and no internet without `internet`.
  Also seen there: `internet` with DNS, a `lan` entry with a port, `lan = true` opening the local network while
  this host's own LAN address and the bridge gateway stay closed, an empty table closing everything, a published
  port answering in each case, `stop` leaving no companion.
- Not run on any real engine: Debian 12's Podman 4.3, Docker 20.10, IPv6 traffic against the host closure, another
  container of the same bridge as a target.
- A jail started without the table prints one warning line (decision 1), after the container started: a start
  that fails prints only its error.
- Checked against the fake engine (`tests/cli/test_network*.py`): the order of the calls, the parser, the rules as
  text. The generated rules were also loaded in a throwaway network namespace with `nft -f` (syntax only; no traffic
  was sent). Not run on a real engine.
- Not done: `containers` (step 3); the log (step 4); command-line rules (step 5); `doctor` has no line for the
  network; under `--dry-run` the rules for the host, the engine's subnets and DNS are not shown (they need the
  companion); no resource limits on the companion. Open questions for a real
  host: what `getent` returns inside the companion under each engine, whether the resolver of a rootless Podman
  jail is its gateway (as the probe saw) in every setup. A local network on public address ranges is opened by `internet = true`
  (or by a `lan` list entry that names it), not by `lan = true`.

## Implemented so far (step 3)

- `[network] containers`: `false` (default), `true`, or a list of `NAME` / `NAME:PORTS` (ports as for `host`, `/udp`
  included; no ports: every port and protocol). A name is `[a-zA-Z0-9][a-zA-Z0-9_.-]*`. Bad values: one line naming the
  key, with an example. `info` (text and `--json`), `net_opens`, audit R3 and the `claude` refusal carry it.
- `net_targets(cfg)`, before anything starts (in `run_args`, with the other checks): one `inspect --type container`
  per name. Refused, in one line: no such container in this engine (when the other engine has one: it runs under the
  other engine and cannot be reached as a container, use `host = [PORT]`), not running, no network with an address (for
  `openjail-llm`: `openjail llm restart` with this version puts it on one). One network and address per target: Docker
  takes `bridge` when the target is on it, else the first network by name; Podman the first by name.
- The companion joins the targets' networks. Docker: created on the default bridge as before; after it started and
  before the facts are read, `network connect NET <companion>` for each target network other than `bridge` (a failure
  removes the companion and stops the start). Podman: with targets, created with one `--network NAME` per distinct target
  network instead of the default one (a rootless Podman container cannot mix the two, nor join one later); without
  targets, or with `containers = true`, nothing changes. Each target adds `--add-host NAME:IP` to the companion (the
  jail shares its hosts file: the name resolves with no DNS) and the companion carries the label
  `openjail.net.targets=name=ip,name=ip`.
- The rules: after the host's two drops and before the engine networks' drop, one `ip daddr IP [tcp|udp dport { ... }]
  counter accept comment "container NAME"` per entry (`ip6 daddr` for an IPv6 address). `containers = true` turns the
  engine networks' drop into an accept of the same sets (the host stays closed). `net_rules` stays pure: the targets
  travel in `facts["targets"]`; under `--dry-run` a comment says they are read at start. Every shape was loaded with
  `nft -f` in a throwaway network namespace (syntax only).
- Stale addresses are reported, not fixed. `net status` prints one line per recorded target (`reachable rule in
  place`, `now has address NEW (the rule and the name still point at OLD)`, `gone or stopped`); a command that finds
  the jail running (`start_server`) prints the same as a `warning:` on stderr, only when something is stale, with no
  engine call when the companion has no label and none when there is no companion. `openjail reload` takes the new
  address.
- `openjail llm`: under Podman, `up` puts the server on the named network `openjail-llm` (`network exists`, else
  `network create --label openjail=1`; a failure is a warning and the server starts as before; `-p` unchanged;
  `--dry-run` prints the commands). Docker: unchanged (the default bridge). The summary prints
  `http://openjail-llm:<container port>/v1` and the `containers = [...]` entry. A server that is running is not
  touched until `openjail llm restart` (the network is not part of `llm_fp`). `uninstall` lists and removes the
  `openjail-llm` network (when it carries the label) in each engine, after the containers.
- Two departures from the plan above: (a) no dedicated "link" network per target. The companion joins a network the
  target is already on, so no container is ever modified; the one exception is the LLM server under Podman, which
  openjail runs itself and puts on its own named network. (b) Stale addresses are detected and reported, not rewritten in
  the companion while the jail runs.
- Checked against the fake engine (`tests/cli/test_network_containers.py`, the rule shapes in
  `test_network_rules.py`); the fake gained `network create|exists|connect|rm|ls`, per-container networks and repeated
  `--network`.
- Seen on a real engine (rootless Podman 5.4): the server restarted on its own network with its host ports still
  answering; a jail whose table names it reaches it by name on the listed port only, with the companion created on
  that network; everything else stays closed.
  Also seen (rootless Podman 5.4 and rootful Docker 29): a target that stops or comes back with another address is
  reported by `net status` and at the next start, and `reload` clears it; a missing name and a container of the
  other engine are refused, in both directions; `containers = true` under Podman opens the containers of the
  host's Docker bridges; with Docker as the jail's engine, a target on the default bridge and one on a user network
  (joined by the companion after its start) are reached on their listed ports only.
- `reload` checks the table (named containers included) before it stops the running jail.
- Not verified on a real engine: the remaining assumptions below. Assumed, not seen: the field names of
  `inspect` (`.State.Running`, `.NetworkSettings.Networks.<net>.IPAddress`) for a user-network container on both
  engines and for a rootless Podman container on its default network (taken to have none); repeated `--network` on one
  Podman `run`, together with `--add-host` and `--userns keep-id`; `network connect` on a running container under Docker;
  `--add-host NAME:IP` with an IPv6 address; `podman network exists`; the jail resolving the name from the shared hosts
  file under both engines; a companion on a user network under Docker (its resolver, 127.0.0.11, stays closed by the
  first rule). Not done: names that resolve to several addresses, a container that is on no network the companion can
  join (refused), live rewriting of the rules, `doctor` lines for `containers`, `containers = true` on rootless Podman
  (the companion's own networks are the default one: only the host's container bridges are known).

## Implemented so far (step 4)

- `[network] log` (`"all"` by default, `"refused"`, `"off"`) and `log_max_mib` (integer, 1 to 1024, default 16); a bad
  value is an error naming the key with an example. `net_cfg()` returns them as `log` and `log_max_mib`. Every
  packet of a connection that is not established reaches the rules, so the kernel's retries of an unanswered attempt
  do too; the listener writes one line per attempt (same verdict, rule, destination and source port within a
  minute).
- The rules (`net_rules`): `log group 1 prefix "allow|refuse COMMENT"` between `counter` and the verdict, the prefix cut
  to 120 characters. `all`: every accept and drop (the DNS accepts, which have no counter, get the statement before
  `accept`); `refused`: the drops only; `off`: the rules are exactly what they were. Loopback, replies and IPv6
  neighbour discovery are never logged. Everything below `ct state established,related accept` only sees connections that
  are not established yet, so no `ct state new` is needed. Every shape (all three modes; internet, lan, host and
  containers; a 120-character prefix) was loaded with `nft -f` in a throwaway network namespace: syntax only.
- The image: `python3` (without recommended packages) and the listener as `/usr/local/bin/openjail-netlog`, label `openjail.net=2`.
  `check_net_image` reads the label before any start: with the log on, anything but `2` is refused with `openjail
  build` (or `log = "off"`); with `log = "off"` any `openjail/net` image is accepted.
- The companion (`net_up`): with the log on, its main process is `python3 /usr/local/bin/openjail-netlog
  /log/connections.log 1 MAX_BYTES WHAT-THE-RULES-OPEN` and `<data dir>/<project hash>/net` is mounted at `/log`, into
  the companion only (the jail never gets it). The folder is set to 777 and the log files to 666 explicitly (umask does not
  matter): under rootful Docker the companion's root keeps only `NET_ADMIN`, no `CAP_DAC_OVERRIDE`, so it can create,
  append and rename only where "other" may, and the same project under another engine is written by another user
  (first Docker start after Podman runs failed on exactly that: the existing file was the user's, 644). The folders
  above it are the user's private ones. No SELinux suffix is added to the mount: openjail has none on any other mount.
- **Departure from the plan: the start waits for the listener's first line.** A single `inspect` after `run -d` would
  nearly always see a container that is still running, since the listener fails a few tens of milliseconds later (it
  cannot write, or cannot bind). `net_up` therefore polls `inspect -f '{{.State.Running}}'` and the log file until
  the listener has written its `# ... started` line (at most 10 s); a companion that is not running, or silent for 10
  s, ends the start: the companion is stopped, the jail is not started, and the message says the connection log could
  not start, shows the last line of `connections.log` when it is the listener's `# ... fatal: ...` note, and names the
  folder and `openjail build`. **No log, no network** is intended: the listener is the main process, so if it dies later
  the companion ends and the jail has no network.
- Stopping a companion: `stop -t 3`, then `rm -f` when that fails (the companion runs with `--rm`), so the listener can
  write its `# ... stopped` line. In `stop`, `reload`, a failed start (`net_down`) and the sweep of a companion left
  behind; printed under `--dry-run`.
- `openjail net log [-f] [-n N]`: the last N lines (default 100; 0: everything), `connections.log.1` then
  `connections.log`; `-f` follows the file (two polls a second), and when it is rotated (another inode, or shorter than
  where it was read) reads what is left of the old one and goes on with the new. No table, `log = "off"` or no file yet:
  one plain line, exit 0. It reads the host's files and needs no running jail.
- `net status` has a line for the log (mode, path, size of both files, cap); `info` has `log` and `log_file` in
  `network` and a few words in its text line; audit has one INFO line next to R3 (logged or not, and where); the
  `openjail init` template has the two keys, commented. `gc` (with and without `--all` and `--days`) never touches the
  `net` folder (it cleans `tmp/` and image tags only); `uninstall` removes it with the data dir. Both are tested.
- One fix in the listener (`net/netlog.py`): the note it writes at the top of a rotated file was not counted in the
  file's size, so the two files could end up over the cap by the length of a note.
- The fake engine plays the listener's start line (or, with the state key `netlog`, a failure line and an exit), since the
  start waits for it. The listener itself (netlink binding, parsing of real logged packets, rotation, clean stop) was run
  in a network namespace on a development machine, IPv4 only, outside any container; its pure parts are unit-tested
  (`tests/cli/test_netlog.py`).
- Not done / not verified: the image was not built here; the listener has not run in a companion under Docker or rootless Podman (that `CAP_NET_ADMIN`
  alone lets it bind the nflog group in the container's namespace, that `nfnetlink_log` is available or loads on
  demand there); the 777 folder and the file the companion's root creates, under rootful Docker, rootless Docker and
  rootless Podman (where the companion's root is the user); a rotation with the file owned by another uid; IPv6 packets
  in the log; a 120-character prefix in the kernel (nft accepts it; only the syntax was loaded); that `stop -t 3` leaves
  the listener time for its last line; SELinux hosts (no relabelling of the mount); `inspect` failing, rather than
  reporting `false`, for a `--rm` container that already ended (both are handled); Debian 12 and Docker 20.10.

- First run on a real engine (rootless Podman 5.4, the new image built there): the listener starts as the
  companion's main process, every attempt of the check script appears with its verdict and rule, `stop` leaves a
  "stopped" line, `net log` and `net log -f` read it. Two changes came out of it: the retries were logged one by
  one (now one line per attempt), and each start logged the kernel's own IPv6 group reports as refused connections
  (now dropped by a rule of their own, neither counted nor logged).
- Rootful Docker 29 as the jail's engine, on a project whose log the Podman runs had created: the first start was
  refused (the companion's root could not append to the user's 644 file); with the folder at 777 and the files at
  666 it starts, logs one line per attempt and appends to that same file. `--net-only host=PORT` was used for that
  run: the port opens whatever the table says, and `net status` without the option reports what is in force.
- Not run on a real engine: `log = "refused"` and `"off"`, rotation at the cap, a log first created under Docker
  and then written under Podman.

- Seen on real engines since (rootful Docker 29, rootless Podman 5.4): `log = "refused"` (drops only), `log = "off"`
  (no listener, the files untouched), rotation at a 1 MiB cap (12,000 refused attempts, none lost, the two files
  under the cap), and one log written by both engines in turn, in each order.

## Refused traffic is answered (after step 5)

Operator's decision, 2026-12-21: tools must fail fast, not hang. The rules that close something (engine resolver,
host, containers, the final one) no longer drop silently: they `reject with icmpx type admin-prohibited`. A program
gets "No route to host" at once for TCP (seen in a network namespace: 0.00 s instead of the connect timeout), and
"Permission denied" over IPv6 by the kernel's mapping (not tried). The answer is generated inside the jail's own
namespace. It is not a TCP reset, so a refusal by the rules does not read as a closed port on a reached machine.
The chain's policy stays drop, and the kernel's IPv6 group reports are still dropped without an answer.

The same day the operator stated the threat model this feature serves: agents being careless, not agents trying to
escape; a container is not a security boundary. The README's network section says so.

## Implemented so far (step 5)

- Two global options, repeatable: `--net RULE` (adds to what the `[network]` table opens) and `--net-only RULE` (replaces
  it; the table's `log` settings are kept). A RULE is `internet`, `lan`, `host`, `containers` (the same as `KEY = true`), or
  `lan=ENTRY`, `host=ENTRY`, `containers=ENTRY` with one entry in the exact syntax of the toml lists: the existing entry
  parsers are used, their error text only renames the source (`--net lan=ENTRY ('lan=...'): ...`). `none` goes with
  `--net-only` only, alone among its options; `--net none`, an unknown key and `internet=...` are errors. Parsed once in
  `main` (`net_cli_parse`) into the module-level `NET_CLI` (None for a script that imports the file: no options).
- `net_cfg()` is the effective configuration everywhere: `net_table_cfg()` (the table alone) merged with `NET_CLI` by
  `net_merge`: the table's openings (nothing when `--net-only` is given or there is no table), plus every `--net-only` rule,
  plus every `--net` rule; `internet` true if any says so; `lan`, `host` and `containers`: `true` wins, else the lists are
  joined without duplicates (same text). A bad table is refused even when `--net-only` replaces it. The start, the `reload`
  check of named containers, the Claude Code refusal (which now suggests `--net internet`), `info`, `net status` and audit
  all read it.
- A project without a table and with `--net` or `--net-only` is filtered by those rules (log defaults: `all`, 16 MiB); the
  "no [network] table" warning is not printed then. `net_down` under `--dry-run` follows the same rule.
- `fingerprint` includes the command-line rules only when some are given (`net_cli_text`), so existing fingerprints do not
  change. A jail that runs with other rules than the current command line gets the existing "`openjail reload` to apply"
  warning; `openjail --net internet reload` applies them. The options apply to the container the command creates, and a
  later command without them says the configuration changed: documented in the README.
- The companion carries the label `openjail.net.opens=<what the rules open, or "nothing">`. `net status` prints the
  effective openings as before (with "(with --net/--net-only from the command line)" when they come from it), and, when the
  running companion's label differs from what the table and command line give now, `in force since its start: <label>` and
  that `openjail reload` applies the current ones. A companion without the label (older) is not judged.
- `info`: the text line says `(with --net/--net-only from the command line)` when they are in effect; `--json`: `network.cli`.
- Shell completion: both options complete like the other global options (`set_completers`), offering `internet lan host
  containers` (and `none` for `--net-only`) as values. Checked with argcomplete's protocol by four cases in
  `tests/completion.sh` and by unit tests of the two completers; not through a real shell's Tab.
- Checked against the fake engine only (`tests/cli/test_network_cli.py`): the parser (every form and refusal), the merge, a
  project without a table, the warning, the fingerprint and the label, `net status`, `info`, Claude Code, the `reload`
  pre-check with `--net containers=missing`, and dry-run goldens.
- Not done / not verified: no real engine saw a companion started with these options (the rules are the same shapes as
  from the table, which were loaded with `nft` in a throwaway namespace); a label value with spaces and commas through
  Docker and Podman (passed as one argument, never through a shell); the unchanged-fingerprint claim rests on the code
  adding to the hash only when options are given, and on the golden snapshots, which normalise the fingerprint; `--net`
  cannot be used after the command word (it is a global option); no per-command rules for a jail that is already running
  (that is `net allow`, a later batch); `doctor` does not know the options.

## Order of work (after the probe)

Steps 1 to 5 are done; step 6 is the later batch.


1. The `openjail/net` image; companion and deny-all (`[network]` empty), ports and aliases moved to it, `stop`/`reload`/`list`/`gc` aware of it.
2. `internet`, `lan`, `host` rules; DNS; `net status`; `info`, `doctor`, `audit`.
3. `containers`: lookup by name, then links, the LLM server first. Done, without the links (see "Implemented so far (step 3)").
4. Logs: listener, file, `net log`, rotation. Done (see "Implemented so far (step 4)").
5. Command-line rules (`--net`, `--net-only`). Done (see "Implemented so far (step 5)").
6. Later batch: openings at run time (`net allow`); rules by domain; deny as the default without a table.

Each step with tests against the fake engine, and one real-host check from the probe's list.
