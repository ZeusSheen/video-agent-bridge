# Third-party notices

The setup page, `ppro_bridge/setup_ui.html` (the window that `setup_bridge.bat` and
`python -m ppro_bridge.setup_ui` open), embeds animated SVG icons from two
MIT-licensed icon sets, found through [movin.design/icons](https://movin.design/icons).
The icons are unmodified apart from being inlined into the page. The rest of this
repository is covered by [LICENSE](LICENSE).

## Material Line Icons (line-md)

- Author: Vjacheslav Trushkin
- Source: <https://github.com/cyberalien/line-md>
- Licence: MIT, reproduced verbatim below

```text
Copyright 2020 Vjacheslav Trushkin

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## SVG Spinners

- Author: Utkarsh Verma
- Source: <https://github.com/n3r4zzurr0/svg-spinners>
- Licence: MIT, reproduced verbatim below

```text
The MIT License (MIT)

Copyright (c) Utkarsh Verma

Permission is hereby granted, free of charge, to any person obtaining a copy of
this software and associated documentation files (the "Software"), to deal in
the Software without restriction, including without limitation the rights to
use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of
the Software, and to permit persons to whom the Software is furnished to do so,
subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS
FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## Inno Setup Simplified Chinese translation (installer only)

`installer/ChineseSimplified.isl`: the Simplified Chinese messages for the Windows installer's wizard, unchanged, from
Inno Setup's repository (github.com/jrsoftware/issrc, tag `is-6_7_1`, `Files/Languages/Unofficial/ChineseSimplified.isl`,
SHA-256 7d544b9bb1d142cfa11f2e5d3cc8abe2e55f8e066c5124e3772675aa236e1278). Translation maintained by Kira
(github.com/kira-96/Inno-Setup-Chinese-Simplified-Translation). Inno Setup itself is only used to build the installer and
is not shipped. Licence of the repository it comes from:

```
Inno Setup License
==================

Except where otherwise noted, all of the documentation and software included in the Inno
Setup package is copyrighted by Jordan Russell.

Copyright (C) 1997-2026 Jordan Russell. All rights reserved.
Portions Copyright (C) 2000-2026 Martijn Laan. All rights reserved.

This software is provided "as-is," without any express or implied warranty. In no event shall
the author be held liable for any damages arising from the use of this software.

Permission is granted to anyone to use this software for any purpose, including commercial
applications, and to alter and redistribute it, provided that the following conditions are met:

1. All redistributions of source code files must retain all copyright notices that are currently
   in place, and this list of conditions without modification.

2. All redistributions in binary form must retain all occurrences of the above copyright notice
   and web site addresses that are currently in place (for example, in the About boxes).

3. The origin of this software must not be misrepresented; you must not claim that you wrote
   the original software. If you use this software to distribute a product, an acknowledgment
   in the product documentation would be appreciated but is not required.

4. Modified versions in source or binary form must be plainly marked as such, and must not
   be misrepresented as being the original software.


Jordan Russell
jr-2020 AT jrsoftware.org
https://jrsoftware.org/
```

## Bundled with the Windows installer only

`VideoAgentBridge-Setup-<version>.exe` brings its own Python and the packages the bridge and its MCP server use, unmodified
from python.org and PyPI (`installer/python.lock.json` and `installer/requirements.lock` pin every file by SHA-256). The
zip contains none of them. Each package's own licence text is installed with it, in its `.dist-info` folder under
`python\Lib\site-packages`. Licences as the packages state them:

- **PSF-2.0:** CPython 3.14.10 (python.org's embeddable package, with its `LICENSE.txt`), pywin32 312,
  typing-extensions 4.16.0
- **MIT:** annotated-types 0.8.0, anyio 4.14.2, attrs 26.1.0, h11 0.16.0, jsonschema 4.26.0, jsonschema-specifications
  2025.9.1, mcp 2.3.0, mcp-types 2.3.0, pip 26.3, pydantic 2.14.3, pydantic-core 2.50.4, PyJWT 2.15.1, referencing
  0.37.0, rpds-py 2026.9.1, truststore 0.10.5, typing-inspection 0.4.5
- **MIT-0:** cffi 2.1.1
- **BSD:** click 8.4.2, colorama 0.4.6, httpcore2 2.16.0, httpx2 2.16.0, idna 3.20, pycparser 2.22, sse-starlette
  3.6.0, starlette 1.10.0, uvicorn 0.54.0, websockets 16.1
- **Apache-2.0:** opentelemetry-api 1.45.2, python-multipart 0.0.33
- **Apache-2.0 OR BSD-3-Clause:** cryptography 50.0.2

## Called, not shipped: Gyroflow

`ppro.py gyro_stabilize` runs [Gyroflow](https://github.com/gyroflow/gyroflow) (GPL-3.0, by Adrian Eddy and
contributors) as a separate program that the user installs. Nothing of Gyroflow is included in this repository.
The bridge's own reader of Sony's `rtmd` motion track (`ppro_bridge/gyro.py`) is original code; its tag names follow
[telemetry-parser](https://github.com/AdrianEddy/telemetry-parser) (MIT OR Apache-2.0).
