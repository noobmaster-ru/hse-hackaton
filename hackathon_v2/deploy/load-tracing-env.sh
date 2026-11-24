# Source from the trusted CLI launcher.
if [ -r /etc/hackathon-v2/langfuse-client.env ]; then
    . /etc/hackathon-v2/langfuse-client.env
    export LANGFUSE_PUBLIC_KEY LANGFUSE_SECRET_KEY LANGFUSE_PROJECT_ID
fi
