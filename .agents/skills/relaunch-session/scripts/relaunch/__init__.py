"""Restart the running agent session with its own launch args, from inside that session.

Two SDKs, named explicitly and never auto-detected: `sdk_claude` and `sdk_copilot`, both
implementing `sdk.Sdk`. `__main__` validates the request while the agent still runs and starts
`worker`, which outlives the tool call: it exits the agent, then types the relaunch line into the
tmux pane that launched it.
"""
