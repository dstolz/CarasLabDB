# An argument given as NULL or NA is "not given": it takes its default, as
# the Python client and the database do, and is never refused.

test_that("a flag or a choice given as NULL or NA takes its default", {
  skip_without_db()
  w <- new_world()
  db <- w$db
  for (missing in list(NULL, NA)) {
    person <- db$add_person(full_name = paste("Default", uniq()), is_active = missing)
    expect_true(db$get_persons(person_id = person)$is_active)
    project <- db$add_project(name = uniq("project-"), is_active = missing)
    expect_true(db$get_projects(project_id = project)$is_active)
    document <- db$add_project_artifact(project_id = w$project, title = "Notes",
                                        kind = missing, storage_root_id = w$root,
                                        relative_path = paste0(uniq("notes-"), ".docx"))
    expect_equal(db$get_project_artifacts(project_artifact_id = document)$kind, "file")
    subject <- uniq("G-")
    db$add_subject(subject_id = subject, project_id = w$project, sex = missing)
    expect_equal(db$get_subjects(subject_id = subject)$sex, "U")
    namespace <- uniq("ns")
    db$add_tag_namespace(namespace = namespace, mutability = "mutable", cardinality = "multi",
                         applies_to = "subject", open_vocabulary = missing)
    expect_true(db$get_tag_namespaces(namespace = namespace)$open_vocabulary)
  }
  # A value that is given is still held to its kind and its choices.
  expect_caras(db$add_person(full_name = "x", is_active = "yes"), "invalidValue")
  expect_caras(db$add_subject(subject_id = uniq("G-"), project_id = w$project, sex = "X"),
               "invalidValue")
})
