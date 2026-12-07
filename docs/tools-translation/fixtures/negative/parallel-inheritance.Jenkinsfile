pipeline {
    agent any
    tools { jdk 'Corporate Java' }
    stages {
        stage('Fanout') {
            parallel {
                stage('A') { steps { sh 'java -version' } }
                stage('B') { steps { sh 'javac -version' } }
            }
        }
    }
}
