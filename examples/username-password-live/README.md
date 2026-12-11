# Disposable hosted username/password proof

The generator executes the real CLI for the same Jenkinsfile with three
explicit schema-2 maps. The hosted workflow contains the resulting job
structures unchanged; the only workflow-level changes are its name and
branch-specific trigger. The positive job checks both distinct synthetic
values by digest without printing values, and checks both variables absent
before and after the binding. Missing-role jobs use one deliberately absent
secret name and fail at preflight; consumers and later stages must be skipped.
No continue-on-error is used.

The two present names are disposable repository test secrets with fixed
non-credential synthetic strings; the other two must remain absent.
Do not use production credentials. The test secrets are removed after
the evidence run; repeat execution requires explicit disposable provisioning.
