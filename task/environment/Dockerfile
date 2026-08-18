# Single image, used for BOTH the agent run and the verifier — canonical TB2, so
# there is no second image built for grading. The agent gets the specification,
# the shipped log and the walkit support package under /app. Ground truth (the
# reference reader and the held-out logs) is overlaid at /tests at verify time
# only, and nothing about it is baked here, so it is unreadable while the agent
# is working.
FROM public.ecr.aws/docker/library/python:3.13-slim-bookworm@sha256:01f42367a0a94ad4bc17111776fd66e3500c1d87c15bbd6055b7371d39c124fb

# Verifier dependencies, baked at BUILD time (pinned) so grading installs nothing.
RUN pip install --no-cache-dir pytest==8.4.1 pytest-json-ctrf==0.3.5

# Specification, log fixture and the support package the task builds on.
RUN mkdir -p /app
COPY data /app

WORKDIR /app
