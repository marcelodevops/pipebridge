pipeline {
    agent any
    tools { jdk 'Corporate Java' }
    stages {
        stage('Override') {
            tools { jdk 'Other Java' }
            steps { sh 'java -version' }
        }
        stage('Inherited') {
            steps { sh 'java -version' }
        }
    }
}
