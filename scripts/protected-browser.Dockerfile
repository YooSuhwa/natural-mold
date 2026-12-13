FROM mcr.microsoft.com/playwright:v1.60.0-noble
RUN apt-get -o Dir::Etc::SourceParts=/dev/null -o Dir::Etc::SourceList=sources.list.d/ubuntu.sources update \
 && apt-get install -y --no-install-recommends libnss3-tools \
 && rm -rf /var/lib/apt/lists/*
