"""The README's architecture diagram (docs/architecture.png), drawn as code with
the `diagrams` library (https://diagrams.mingrammer.com) and Graphviz.

Render from the repository root, in a throwaway container (nothing installed locally):

    docker run --rm -v "$PWD:/work" -w /work python:3.12-slim sh -c \
      "apt-get update -qq && apt-get install -y -qq graphviz fonts-dejavu-core >/dev/null \
       && pip install -q diagrams==0.25.1 pillow==11.0.0 && python docs/architecture.py"

Or locally with Graphviz installed: pip install diagrams==0.25.1 pillow==11.0.0,
then python docs/architecture.py.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from diagrams import Cluster, Diagram, Edge
from diagrams.aws.compute import ECR, EC2ElasticIpAddress
from diagrams.aws.cost import Budgets
from diagrams.aws.management import ParameterStore, SystemsManager
from diagrams.aws.network import CloudFront
from diagrams.aws.security import IAMRole
from diagrams.aws.storage import S3
from diagrams.custom import Custom
from diagrams.onprem.ci import GithubActions
from diagrams.onprem.client import User, Users
from diagrams.onprem.database import Neo4J, PostgreSQL
from diagrams.onprem.iac import Terraform
from diagrams.onprem.vcs import Github
from diagrams.programming.framework import FastAPI, Nextjs
from diagrams.programming.language import Python
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).with_suffix("")  # writes docs/architecture.png
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

# The library has no icons for these services, so each gets a plain labelled badge.
BADGES = {
    "anthropic": ("Claude", "#C96442"),
    "openai": ("OpenAI", "#111827"),
    "cohere": ("Cohere", "#39594D"),
    "langfuse": ("Langfuse", "#1D4ED8"),
}

GRAPH = {
    "fontname": "DejaVu Sans", "fontsize": "26", "labelloc": "t", "pad": "0.5",
    "nodesep": "0.9", "ranksep": "1.3", "splines": "spline", "bgcolor": "white",
}
NODE = {"fontname": "DejaVu Sans", "fontsize": "13"}
EDGE = {"fontname": "DejaVu Sans", "fontsize": "11", "color": "#4B5563", "fontcolor": "#374151"}


def cluster_style(fill: str, border: str) -> dict:
    return {"bgcolor": fill, "pencolor": border, "fontname": "DejaVu Sans", "fontsize": "15",
            "labeljust": "l", "style": "rounded", "margin": "18"}


def badge(path: Path, text: str, colour: str) -> str:
    size = 256
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 8, size - 8, size - 8), radius=52, fill=colour)
    try:
        font_size = 64
        font = ImageFont.truetype(BOLD, font_size)
        while draw.textlength(text, font=font) > size - 44 and font_size > 20:
            font_size -= 2
            font = ImageFont.truetype(BOLD, font_size)
    except OSError:
        font = ImageFont.load_default()
    draw.text((size / 2, size / 2), text, fill="white", font=font, anchor="mm")
    image.save(path)
    return str(path)


def main() -> None:
    icons = Path(tempfile.mkdtemp())
    logo = {name: badge(icons / f"{name}.png", text, colour) for name, (text, colour) in BADGES.items()}

    with Diagram("RootCause: AI incident root-cause analysis on AWS", filename=str(OUT), outformat="png",
                 show=False, direction="LR", graph_attr=GRAPH, node_attr=NODE, edge_attr=EDGE):
        visitors = Users("Visitors\n(daily limits)")
        owner = User("Owner\n(API key)")
        cdn = CloudFront("CloudFront\nHTTPS · security headers")

        with Cluster("AWS us-east-1 · every resource defined in Terraform",
                     graph_attr=cluster_style("#FFF8EF", "#F59E0B")):
            with Cluster("VPC public subnet · inbound only port 80 from CloudFront",
                         graph_attr=cluster_style("#EEF6FF", "#60A5FA")):
                eip = EC2ElasticIpAddress("Elastic IP")
                with Cluster("EC2 t3.small · Docker Compose",
                             graph_attr=cluster_style("#FFFFFF", "#9CA3AF")):
                    frontend = Nextjs("Frontend\nNext.js")
                    api = FastAPI("API\nFastAPI")
                    worker = Python("Worker\nLangGraph pipeline")
                    postgres = PostgreSQL("PostgreSQL 16 + pgvector\nincidents · job queue\n· embeddings")

            role = IAMRole("IAM deploy role\nmain branch only")
            ecr = ECR("ECR\nimages")
            backups = S3("S3\nbackups · bundles")
            ssm = SystemsManager("Systems Manager\n(no SSH)")
            secrets = ParameterStore("Parameter Store\nsecrets")
            Budgets("Budgets\ncost alerts")

        with Cluster("External AI services", graph_attr=cluster_style("#F5F3FF", "#A78BFA")):
            claude = Custom("Anthropic\nClaude Haiku 5.5\nroot-cause analysis", logo["anthropic"])
            openai = Custom("OpenAI\ngpt-4o-mini\ntriage · fix plan", logo["openai"])
            cohere = Custom("Cohere\nembeddings · rerank", logo["cohere"])
            langfuse = Custom("Langfuse\nLLM tracing", logo["langfuse"])
            neo4j = Neo4J("Neo4j (optional)\nservice graph")

        with Cluster("Code and delivery", graph_attr=cluster_style("#F3F4F6", "#9CA3AF")):
            github = Github("GitHub\nrepository")
            actions = GithubActions("GitHub Actions\nCI · Deploy to AWS")
            Terraform("Terraform\ninfrastructure as code")

        # Requests
        visitors >> Edge(label="HTTPS") >> cdn
        owner >> Edge(label="HTTPS") >> cdn
        cdn >> Edge(label="HTTP :80\n+ secret origin header") >> eip >> frontend
        frontend >> Edge(label="/api") >> api
        api >> Edge(label="incident + job\n(one transaction)") >> postgres
        postgres >> Edge(label="claim job\n(SKIP LOCKED lease)") >> worker

        # The pipeline's external calls
        # The pipeline (triage → retrieval → RCA → remediation) calls these APIs.
        for service in (claude, openai, cohere, langfuse):
            worker >> Edge(style="dashed") >> service
        worker >> Edge(style="dotted") >> neo4j

        # Operations
        secrets >> Edge(xlabel=".env at deploy", style="dotted") >> api
        ecr >> Edge(xlabel="pull", style="dotted") >> api
        ssm >> Edge(xlabel="deploy · admin", style="dotted") >> api
        postgres >> Edge(xlabel="pg_dump", style="dotted") >> backups

        # Delivery: short-lived OIDC credentials, no stored AWS keys
        github >> actions >> Edge(label="OIDC token\n(no stored keys)") >> role
        role >> Edge(label="push", style="dotted") >> ecr
        role >> Edge(label="bundle", style="dotted") >> backups
        role >> Edge(label="run deploy", style="dotted") >> ssm


if __name__ == "__main__":
    main()
