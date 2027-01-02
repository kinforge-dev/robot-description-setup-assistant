# Contributing

Thank you for helping. This page says how a change gets in. [docs/development.md](docs/development.md) says how to
build, run and test the app.

## 1. An issue first

Every change starts with an issue. Use one of the [issue forms](https://github.com/tinfoilmoon/robot-description-setup-assistant/issues/new/choose):
**Bug** for something that does not work, **Change** for something new or different, **Request a robot** for a
model the catalog does not have yet. Blank issues are off.

## 2. Then a pull request

- Name the issue under **Linked Issue** with `Closes #<number>`. A pull request without one fails the check `validate-pr`.
- Fill in every section of the [template](.github/pull_request_template.md): what changes and how it works, pictures,
  and how you tested it. Remove the comment under **Description** and tick every box of the **Checklist**, or
  `validate-pr` fails.
- Add before and after pictures of everything that looks different. Upload them, and any video, on the pull
  request page (drag them into the description), so GitHub hosts them. Do not commit them to the repository.
- A change of a robot package goes to the repository of that package, with its own issue and pull request.
- Pull requests are merged with squash once CI passes.

## 3. Build with care on a small machine

Building every package at once can use all the memory of an old computer. Build one at a time:

```bash
colcon build --parallel-workers 1 --packages-select rdsa_parts
```

## 4. Licenses of robot models

- Only models under an open license (BSD, Apache) or published by their manufacturer. Never meshes taken from RoboDK or
  another program whose terms do not allow it. Payload and reach figures are fine.
- Keep `THIRD_PARTY.md` and the license texts of each package up to date.
- Commit simplified meshes only, and no generated files: CI makes the small meshes for the browser and publishes them as
  a pre-release.
