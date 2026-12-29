"""Configure Git authentication for the current child process only."""
import os
import re
import sys


def _git_host(env):
    raw = (env.get('TRIDOCK_GIT_HOST') or '').strip()
    if not raw:
        return 'github.com'
    if not re.fullmatch(r'[A-Za-z0-9.-]+(?::[0-9]{1,5})?', raw):
        raise ValueError(f'Invalid TRIDOCK_GIT_HOST: {raw!r}')
    return raw


def configure(env):
    # Keep tokens out of git URLs, config keys, logs, and repository remotes.
    token_var = 'TRIDOCK_GIT_TOKEN' if env.get('TRIDOCK_GIT_TOKEN') else 'TRIDOCK_GITLAB_TOKEN'
    user_var = 'TRIDOCK_GIT_USER' if env.get('TRIDOCK_GIT_USER') else 'TRIDOCK_GITLAB_USER'
    if env.get(token_var):
        host = _git_host(env)
        index = int(env.get('GIT_CONFIG_COUNT', '0'))
        for key, value in [
            (f'url.https://{host}/.insteadOf', f'git@{host}:'),
            (f'credential.https://{host}.helper', ''),
            (f'credential.https://{host}.helper',
             f'!f() {{ if test "$1" = get; then printf "username=%s\\npassword=%s\\n" '
             f'"${{{user_var}:-oauth2}}" "${token_var}"; fi; }}; f'),
        ]:
            env[f'GIT_CONFIG_KEY_{index}'] = key
            env[f'GIT_CONFIG_VALUE_{index}'] = value
            index += 1
        env['GIT_CONFIG_COUNT'] = str(index)
        env['GIT_TERMINAL_PROMPT'] = '0'


if __name__ == '__main__':
    config = os.environ.copy()
    configure(config)
    os.execvpe(sys.argv[1], sys.argv[1:], config)
