"""Registry of generic, config-driven job sites.

Two kinds of site are supported:

* ``board``  - a job board. Listings are collected from ``search_urls`` and the tool
  applies to each one (on the board itself, or by following its link to the company ATS).
* ``talent`` - a vetted-talent marketplace (Toptal, Turing, ...). There are no per-job
  listings: you apply once to join the network. Modelled as a single synthetic job so it
  is submitted once and then remembered in ``applied_jobs.json``.

The URLs and link patterns here are best-effort defaults; every one can be overridden
per site in ``config.yaml`` (``search_urls``, ``apply_url``, ``job_href_pattern``).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SiteSpec:
    key: str
    label: str
    origin: str
    kind: str = "board"  # board | talent
    login_url: str = ""
    login_required: bool = True
    cookie_domain: str = ""
    search_urls: tuple[str, ...] = ()
    apply_url: str = ""  # talent sites: the "join / apply" page
    # Regex matched against an anchor's path (+query) to recognise a job-detail link.
    job_href_pattern: str = r"/jobs?/[^/?#]+"
    # Apply opens a signup gate on some postings: submit only if a resume or message field shows.
    require_form: bool = False
    notes: str = field(default="", compare=False)

    @property
    def domain(self) -> str:
        return self.cookie_domain or ("." + self.origin.split("//", 1)[-1].removeprefix("www."))


_SPECS = (
    SiteSpec(
        key="cutshort",
        label="Cutshort",
        origin="https://cutshort.io",
        login_url="https://cutshort.io/profile/all-jobs",
        apply_url="https://cutshort.io/profile/all-jobs",  # used to verify the login
        cookie_domain=".cutshort.io",
    ),
    SiteSpec(
        key="lemon",
        label="Lemon.io",
        origin="https://lemon.io",
        kind="talent",
        login_url="https://lemon.io/login/",
        apply_url="https://lemon.io/for-developers/",
    ),
    SiteSpec(
        key="tophire",
        label="TopHire",
        origin="https://tophire.co",
        kind="talent",
        login_url="https://tophire.co/login",
        apply_url="https://tophire.co/",
    ),
    SiteSpec(
        key="arc",
        label="Arc.dev",
        origin="https://arc.dev",
        kind="talent",
        login_url="https://arc.dev/login",
        apply_url="https://arc.dev/talent-signup",
    ),
    SiteSpec(
        key="underdog",
        label="Underdog.io",
        origin="https://underdog.io",
        kind="talent",
        login_url="https://underdog.io/login",
        apply_url="https://underdog.io/",
    ),
    SiteSpec(
        key="turing",
        label="Turing",
        origin="https://www.turing.com",
        kind="talent",
        login_url="https://developers.turing.com/login",
        apply_url="https://developers.turing.com/",
        cookie_domain=".turing.com",
    ),
    SiteSpec(
        key="toptal",
        label="Toptal",
        origin="https://www.toptal.com",
        kind="talent",
        login_url="https://www.toptal.com/login",
        apply_url="https://www.toptal.com/talent/apply",
        cookie_domain=".toptal.com",
    ),
    SiteSpec(
        key="lhh",
        label="LHH",
        origin="https://www.lhh.com",
        login_required=False,
        search_urls=(),  # set search_urls in config (LHH search URLs are region specific)
        job_href_pattern=r"/(?:jobs?|job-details|job-search)/[^/?#]+",
        cookie_domain=".lhh.com",
    ),
    SiteSpec(
        key="naukrigulf",
        label="NaukriGulf",
        origin="https://www.naukrigulf.com",
        login_url="https://www.naukrigulf.com/login",
        search_urls=("https://www.naukrigulf.com/software-engineer-jobs",),
        job_href_pattern=r"(?:job-listings-|-jobs?-in-)[^?#]*\d{5,}",
        cookie_domain=".naukrigulf.com",
    ),
    SiteSpec(
        key="weekday",
        label="Weekday",
        origin="https://jobs.weekday.works",
        login_url="https://jobs.weekday.works/",
        search_urls=(),  # personalised feed differs per account - set search_urls in config
        job_href_pattern=r"^/[a-z0-9][^/?#]*-[^/?#]+$",  # job pages are root slugs: /<company>-<role>
        cookie_domain=".weekday.works",
    ),
    SiteSpec(
        key="workatastartup",
        label="Work at a Startup (YC)",
        origin="https://www.workatastartup.com",
        login_url="https://account.ycombinator.com/?continue=https%3A%2F%2Fwww.workatastartup.com%2F",
        search_urls=(
            "https://www.workatastartup.com/companies?jobType=fulltime&role=eng&sortBy=created_desc&layout=list-compact",
        ),
        job_href_pattern=r"/jobs/\d+",
        cookie_domain=".workatastartup.com",
    ),
    SiteSpec(
        key="ats",
        label="Company ATS (Greenhouse/Lever/Ashby)",
        origin="https://job-boards.greenhouse.io",
        login_required=False,
        notes="Boards found via HN Who is hiring, Himalayas and RemoteOK; see the `ats:` config section.",
    ),
    SiteSpec(
        key="tokyodev",
        label="TokyoDev",
        origin="https://www.tokyodev.com",
        login_required=False,
        search_urls=("https://www.tokyodev.com/jobs",),
        job_href_pattern=r"/companies/[^/]+/jobs/[^/?#]+",
        cookie_domain=".tokyodev.com",
    ),
    SiteSpec(
        key="japandev",
        label="Japan Dev",
        origin="https://japan-dev.com",
        login_required=False,
        search_urls=("https://japan-dev.com/jobs",),
        job_href_pattern=r"/jobs/[^/?#]+/[^/?#]+",
        cookie_domain=".japan-dev.com",
        require_form=True,
    ),
)

SITES: dict[str, SiteSpec] = {s.key: s for s in _SPECS}
SITE_KEYS: tuple[str, ...] = tuple(SITES)
