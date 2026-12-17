### Fixed

- **`nx ci wait` refuses a sha the current checkout does not hold instead of waiting on the wrong repository.** Without `--repo` and `--gh-repo` the wait takes both from the checkout's origin remote. Run from another repository, it parked for the whole timeout on a board topic and a GitHub repository that could never list the sha. It now checks that the sha is a commit of the checkout and exits 5 at once when it is not, naming `--repo` and `--gh-repo`. Given both flags, it runs from anywhere.
