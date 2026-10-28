"""`python -m mktagent <command>` - same as the `mktagent` launcher, but runs through the signed python.exe, so it
also works on PCs where Windows Smart App Control blocks the unsigned launcher pip generates."""
from .cli import main

main()
