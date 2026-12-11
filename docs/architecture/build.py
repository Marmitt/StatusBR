"""Draw docs/img/architecture.svg, the AWS-style diagram in the README.

Run from the repo root after changing the layout:

    python3 docs/architecture/build.py

Standard library only. Icons are the official AWS Architecture Icons
(package of 31 Jul 2026, aws.amazon.com/architecture/icons), which AWS
allows in architecture diagrams. Only the ones used here are in icons/.
Group boxes follow AWS's colours: AWS Cloud, Region (dashed teal), VPC
(purple), public subnet (green), EC2 instance contents (orange).
"""

import re
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE.parent / "img" / "architecture.svg"
W, H = 1200, 830

INK = "#232F3E"  # AWS "squid ink": text, lines and number badges
SOFT = "#545B64"  # edge labels
FONT = "'Amazon Ember', Helvetica, Arial, sans-serif"

parts = []


def icon(name, cx, cy, size):
    """Inline one AWS icon, centred on (cx, cy)."""
    svg = (HERE / "icons" / f"{name}.svg").read_text()
    view_box = re.search(r'viewBox="([^"]+)"', svg).group(1)
    body = svg[svg.index(">", svg.index("<svg")) + 1 : svg.rindex("</svg>")]
    body = re.sub(r"<title>.*?</title>", "", body, flags=re.S)
    body = re.sub(r'\s(id|sketch:type)="[^"]*"', "", body)  # avoid duplicate ids
    x, y = cx - size / 2, cy - size / 2
    parts.append(
        f'<svg x="{x}" y="{y}" width="{size}" height="{size}" viewBox="{view_box}">'
        f"{body.strip()}</svg>"
    )


def text(x, y, lines, size=13, anchor="middle", color=INK, weight="normal"):
    if isinstance(lines, str):
        lines = [lines]
    spans = "".join(
        f'<tspan x="{x}" dy="{0 if i == 0 else size + 3}">{line}</tspan>'
        for i, line in enumerate(lines)
    )
    parts.append(
        f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" '
        f'fill="{color}" font-weight="{weight}">{spans}</text>'
    )


def node(name, cx, cy, label, size=48, side="below"):
    icon(name, cx, cy, size)
    if side == "below":
        text(cx, cy + size / 2 + 16, label)
    else:  # label to the right of the icon
        text(cx + size / 2 + 10, cy - 3, label, anchor="start")


def group(x, y, w, h, icon_name, label, stroke, fill="none", dashed=False):
    dash = ' stroke-dasharray="6 4"' if dashed else ""
    parts.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" '
        f'stroke="{stroke}" stroke-width="1.5"{dash}/>'
    )
    icon(icon_name, x + 13, y + 13, 26)
    text(x + 34, y + 18, label, anchor="start")


def arrow(points, label=None, at=None, number=None, dashed=False):
    """A line through `points` with an arrowhead at the end.

    `label` is written at `at` (x, y, anchor); `number` puts a numbered badge
    on the middle of the segment given as (x, y).
    """
    path = " ".join(f"{x},{y}" for x, y in points)
    dash = ' stroke-dasharray="5 4"' if dashed else ""
    parts.append(
        f'<polyline points="{path}" fill="none" stroke="{INK}" stroke-width="1.5"'
        f'{dash} marker-end="url(#head)"/>'
    )
    if label:
        x, y, anchor = at
        text(x, y, label, size=12, anchor=anchor, color=SOFT)
    if number:
        n, (x, y) = number
        parts.append(f'<circle cx="{x}" cy="{y}" r="11" fill="{INK}"/>')
        text(x, y + 4.5, str(n), size=13, color="#FFFFFF", weight="bold")


# Boxes, outermost first, so inner ones are drawn on top.
group(150, 130, 1025, 685, "AWS-Cloud-logo_32", "AWS Cloud", INK)
group(
    170,
    172,
    985,
    625,
    "Region_32",
    "Region sa-east-1 (São Paulo)",
    "#00A4A6",
    dashed=True,
)
group(530, 222, 405, 555, "Virtual-private-cloud-VPC_32", "VPC", "#8C4FFF")
group(
    545, 262, 375, 500, "Public-subnet_32", "Public subnet", "#7AA116", fill="#F2F6E8"
)
group(
    560,
    302,
    345,
    445,
    "EC2-instance-contents_32",
    "EC2 t4g.small, Docker Compose",
    "#ED7100",
    fill="#FFFFFF",
)

# 1. Visitors reach the page through the internet gateway.
node("Res_Users_48_Light", 650, 52, "Visitors")
arrow([(650, 100), (650, 200)], "HTTPS", (667, 116, "start"), (1, (650, 112)))
icon("Res_Amazon-VPC_Internet-Gateway_48", 650, 222, 40)
text(678, 212, "Internet gateway", size=12, anchor="start", color=SOFT)
arrow([(650, 242), (650, 368)])

# Inside the server: five containers and the host's timers.
node(
    "Res_Amazon-Elastic-Container-Service_Container-1_48", 650, 390, "Caddy (HTTPS)", 40
)
node("Res_Amazon-Elastic-Container-Service_Container-1_48", 840, 390, "checker", 40)
node(
    "Res_Amazon-Elastic-Container-Service_Container-1_48", 650, 510, "web (FastAPI)", 40
)
node("Res_Database_48_Light", 840, 510, "Postgres 17", 40)
arrow([(650, 432), (650, 486)])
arrow([(674, 510), (814, 510)], "read only", (744, 502, "middle"))
arrow([(840, 432), (840, 486)], "insert only", (832, 464, "end"))
node(
    "Res_Gear_48_Light",
    650,
    640,
    ["systemd timers:", "backup, health,", "queue credentials"],
    40,
    "right",
)

# 2. The server's checker asks each government service at :00, :10, ...
node("Res_Globe_48_Light", 840, 52, "5 government services")
arrow(
    [(840, 368), (840, 100)],
    "HTTPS, every 10 min (:00)",
    (857, 116, "start"),
    (2, (840, 112)),
)

# 3. A push to main: GitHub gets a 15-minute role and Systems Manager deploys.
node("Res_Git-Repository_48_Light", 68, 390, ["GitHub Actions", "lint, test, scan"])
node(
    "Arch_AWS-Identity-and-Access-Management_48",
    240,
    390,
    ["IAM deploy role", "(OIDC, 15 min)"],
)
node("Arch_AWS-Systems-Manager_48", 390, 390, ["Systems Manager", "Run Command"])
arrow([(92, 390), (214, 390)], number=(3, (121, 390)))
arrow([(266, 390), (364, 390)])
arrow([(416, 390), (558, 390)], "deploy commit", (473, 380, "middle"))

# Secrets: read once at boot.
node(
    "Res_AWS-Systems-Manager_Parameter-Store_48",
    390,
    510,
    ["Parameter Store", "(passwords)"],
)
arrow([(416, 510), (558, 510)], "at boot", (473, 500, "middle"), dashed=True)

# 4. Nightly backup, append-only.
node("Arch_Amazon-Simple-Storage-Service_48", 390, 640, ["S3 backups", "(append-only)"])
arrow(
    [(626, 640), (416, 640)], "nightly pg_dump", (473, 630, "middle"), (4, (595, 640))
)

# 5. Health numbers every 5 minutes; alarms email on trouble.
node("Arch_Amazon-CloudWatch_48", 390, 735, "CloudWatch alarms")
node("Arch_Amazon-Simple-Notification-Service_48", 240, 735, "SNS")
node("Res_Email_48_Light", 68, 735, "Your email")
arrow(
    [(650, 662), (650, 735), (416, 735)],
    "every 5 min",
    (473, 727, "middle"),
    (5, (595, 735)),
)
arrow([(364, 735), (266, 735)], "alarm", (315, 727, "middle"))
arrow([(214, 735), (92, 735)], "email", (121, 727, "middle"))

# 6. Second location: a Lambda outside the VPC checks at :05, :15, ... and
# queues its results; the collector on the server saves them. Together each
# site is checked every 5 minutes, from two places.
node(
    "Res_Amazon-EventBridge_Scheduler_48",
    1045,
    250,
    ["EventBridge Scheduler", ":05, :15, :25 ..."],
)
node("Arch_AWS-Lambda_48", 1045, 390, ["Lambda checker", "(outside the VPC)"])
node(
    "Arch_Amazon-Simple-Queue-Service_48", 1045, 640, ["SQS queue", "(+ dead letters)"]
)
arrow([(1045, 314), (1045, 364)])
arrow(
    [(1069, 390), (1120, 390), (1120, 52), (866, 52)],
    "HTTPS, every 10 min (:05)",
    (990, 44, "middle"),
    (6, (1120, 112)),
)
arrow([(1045, 454), (1045, 614)], "results", (1053, 540, "start"))
node("Res_Amazon-Elastic-Container-Service_Container-1_48", 840, 640, "collector", 40)
arrow([(1019, 640), (862, 640)], "long poll", (975, 632, "middle"))
arrow([(840, 618), (840, 558)], "insert only", (832, 594, "end"))

TITLE = (
    "StatusBR architecture on AWS: visitors, checks from two places, deploys, "
    "backups and alarms"
)
ARROWHEAD = (
    '<marker id="head" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
    f'markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" '
    f'fill="{INK}"/></marker>'
)
svg = "\n".join(
    [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
        f'width="{W}" height="{H}" font-family="{FONT}" role="img" '
        'aria-labelledby="title">',
        f'<title id="title">{TITLE}</title>',
        f"<defs>{ARROWHEAD}</defs>",
        # White background: stays readable in GitHub's dark mode.
        f'<rect width="{W}" height="{H}" fill="#FFFFFF"/>',
        *parts,
        "</svg>",
        "",
    ]
)
OUT.write_text(svg)
print(f"wrote {OUT} ({len(svg) // 1024} KB)")
