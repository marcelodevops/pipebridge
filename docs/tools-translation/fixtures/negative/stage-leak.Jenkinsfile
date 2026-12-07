pipeline {
    agent any
    stages {
        stage('Scoped') {
            tools { jdk 'Corporate Java' }
            steps { sh 'java -version' }
        }
        stage('Unscoped') {
            steps { sh 'printf "%s\n" "$JAVA_HOME"' }
        }
    }
}
