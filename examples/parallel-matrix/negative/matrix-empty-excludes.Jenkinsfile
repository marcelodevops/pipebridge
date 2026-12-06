pipeline {
    agent any
    stages {
        stage('Empty Matrix') {
            matrix {
                axes {
                    axis {
                        name 'TARGET'
                        values 'linux', 'macos'
                    }
                }
                excludes {
                    exclude {
                        axis {
                            name 'TARGET'
                            values 'linux', 'macos'
                        }
                    }
                }
                stages {
                    stage('Run') {
                        steps {
                            sh 'echo "Running ${TARGET}"'
                        }
                    }
                }
            }
        }
    }
}
