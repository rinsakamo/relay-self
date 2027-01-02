# Third-party notices

The generated Minecraft 1.21.8 registry facts under
`src/relay_v02/world_profiles/` (and their generation scripts in
`adapters/mineflayer/`) include data derived from the following pinned
PrismarineJS projects. The generated profiles are physical facts and bounded
production relations, not a claim that a recipe is currently executable or
that Self has observed a particular item.

- [node-minecraft-data 3.116.0](https://github.com/PrismarineJS/node-minecraft-data/tree/fce2689caaa5d91054e6ddc87c4d1e8edd7ec735)
  by Romain Beaumont and contributors; its package declares MIT. It includes
  [minecraft-data at ac04cd10](https://github.com/PrismarineJS/minecraft-data/tree/ac04cd10adacb02f37685398b3ff36602a59160b).
  The [upstream dataset README license section](https://github.com/PrismarineJS/minecraft-data/blob/ac04cd10adacb02f37685398b3ff36602a59160b/README.md#license)
  declares MIT and credits data gathered from wiki.vg and minecraft.gamepedia.com.
  Neither pinned upstream has a separate copyright notice file at its root.
- [prismarine-registry 1.12.0](https://github.com/PrismarineJS/prismarine-registry),
  MIT, Copyright (c) 2020 PrismarineJS. The installed package's notice follows.

Minecraft is a third-party game; this project is independent.

MIT License

Copyright (c) 2020 PrismarineJS

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## Optional E13 semantic recall
The optional local embedding adapter supports hotchpotch's
[bekko-embedding-v1-a8m](https://huggingface.co/hotchpotch/bekko-embedding-v1-a8m)
(MIT; the separately obtained pinned model assets are not redistributed).
OpenVINO and Hugging Face Tokenizers are optional separately installed
runtime dependencies. No third-party TrailMem source was copied.

## Optional local Minecraft preview

[Prismarine Viewer 1.33.0](https://github.com/PrismarineJS/prismarine-viewer/tree/1.33.0)
is an optional separately installed dependency (MIT, Copyright (c) 2020
PrismarineJS; its notice is the same MIT notice reproduced above). Its
pinned npm runtime dependency tree is recorded in
`adapters/mineflayer/preview/package-lock.json`. Each dependency retains
its own applicable license and notices in the installed package; inclusion
in this lockfile is not a relicensing.

The preview source does not vendor the viewer bundle, its `node_modules`
or the Minecraft asset files. The installed renderer uses its own
Minecraft-compatible models/textures; code licenses do not confer rights
to Mojang/Microsoft game assets. See the
[Minecraft EULA](https://www.minecraft.net/en-us/eula) and
[Minecraft Usage Guidelines](https://www.minecraft.net/en-us/usage-guidelines)
before redistributing assets or broadcasting gameplay. The local preview
does not itself publish or enable a public stream.
