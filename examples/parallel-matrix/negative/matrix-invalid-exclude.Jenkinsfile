pipeline {
    agent any
    stages {
        stage('Invalid Exclude Matrix') {
            matrix {
                axes {
                    axis {
                        name 'OS'
                        values 'ubuntu-latest', 'macos-latest'
                    }
                }
                excludes {
                    exclude {
                        axis {
                            name 'MISSING_AXIS'
                            values 'ubuntu-latest'
                        }
                    }
                }
                stages {
                    stage('Run') {
                        steps {
                            sh 'echo "invalid exclude"'
                        }
                    }
                }
            }
        }
    }
}
