# The catalog

The app shows every robot that a package of the ROS workspace lists in a file named `catalog.yaml`. The file is
installed next to the robots it describes, so a robot package can be used, changed and released on its own. There is no
other list: install a package, start the app again, and its robots are there.

[`rdsa_parts/catalog.yaml`](../rdsa_parts/catalog.yaml) does this for packages of others, which have no such file:
Universal Robots, FANUC, KUKA, Yaskawa and Robotiq.

## Add a package

1. Write `catalog.yaml` in the root of the package.
2. Put one picture per robot into `images/<id>.webp`. `tools/render_images.py` draws them with the 3D viewer.
3. Install both in `CMakeLists.txt`:

   ```cmake
   install(DIRECTORY images meshes urdf DESTINATION share/${PROJECT_NAME})
   install(FILES catalog.yaml DESTINATION share/${PROJECT_NAME})
   ```

```yaml
catalog_version: 1
brands:
  acme:                      # used in web addresses
    name: Acme
    website: https://acme.example
    repository: https://github.com/acme/acme_robot_descriptions
    parts:
      acme_10: {name: Acme 10, axes: 6, payload_kg: 10, reach_mm: 1400, weight_kg: 120, repeatability_mm: 0.03}
      acme_c5: {name: Acme C5, axes: 6, payload_kg: 5, reach_mm: 900, collaborative: true}
```

This is all when the package follows the convention: `urdf/<id>_macro.xacro` holds a macro named `<id>` with the
parameters `prefix`, `parent` and `*origin`, and the arm ends in the link `tool0`.

## Data sheet values

| Key | Meaning |
|---|---|
| `axes` | Number of joints that can be moved |
| `payload_kg`, `reach_mm`, `weight_kg`, `repeatability_mm` | As in the data sheet |
| `collaborative` | `true` for robots that are made to work next to people |

Leave out what you do not know. The app then does not show it, and a filter for this value does not find the robot.

## When a package is different

These keys can stand in a part, or in a brand for all its parts. `{id}` stands for the id of the part.

| Key | Default | Meaning |
|---|---|---|
| `type` | `arm` | `arm`, `end_effector` or `base` |
| `package` | The package with this file | ROS package that holds the xacro file |
| `xacro` | `urdf/{id}_macro.xacro` | File with the macro, inside of the package |
| `macro` | `{id}` | Name of the macro |
| `prefix` | `prefix` | Name of its parameter for the prefix |
| `args` | none | Its other parameters. `$(find <package>)` works, and `{package}` stands for the package of the part |
| `flange` | `tool0` for arms, `mount_point` for bases | Link that the next part goes on |
| `child` | none | For a macro that needs the name of a link to hang on the arm, as those of FANUC do: the name of this parameter. The app makes a link `<prefix><id>_end` for it |
| `root` | none | For a macro without `parent` and `*origin`, as those of KUKA and Yaskawa: its first link. The app makes a joint from the part below to it |
| `flange_rpy` | `0 0 0` | Turns the next part on the flange, for an arm whose flange has no z axis that points out. Adds the link `<id>_flange` |
| `tcp` | none | Of an end-effector: its tool point, `x y z` in metres from where it is mounted. Adds the link `<id>_tcp`, for MoveIt and tools that need a TCP |
| `description` | "Acme industrial robot" | One sentence for the page |

Ids consist of `a-z`, `0-9` and `_`, and must differ between all packages. If two packages use the same id, the first
one keeps it.

## Mistakes

A file with a mistake, such as an unknown key, a list where names are expected or a negative payload, is left out as a
whole, and the log of `run.sh` says which value of which file is wrong. The robots of the other packages still work. `tools/robot_check/check.sh <package folder>` checks a package
completely: the catalog, the pictures, and every robot model.
