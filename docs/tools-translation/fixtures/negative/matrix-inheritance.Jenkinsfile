pipeline {
    agent any
    tools { jdk 'Corporate Java' }
    stages {
        stage('Cells') {
            matrix {
                axes {
                    axis { name 'TARGET'
                        values 'a', 'b' }
                }
                stages {
                    stage('Build') { steps { sh 'java -version' } }
                }
            }
        }
    }
}
