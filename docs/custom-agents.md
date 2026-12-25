# Other agents

Any CLI agent can be registered by subclassing `ProviderAdapter` and calling `register_provider`:

```python
from overseer.providers import ProviderAdapter, register_provider

class MyAgentAdapter(ProviderAdapter):
    name = "my-agent"

    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):
        return ["my-agent-cli", "--prompt-file", str(prompt_path), "--output", str(out_path)]

register_provider("my-agent", MyAgentAdapter)
```
