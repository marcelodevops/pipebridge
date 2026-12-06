pipeline {
    agent any
    stages {
        stage('Oversized Matrix') {
            matrix {
                axes {
                    axis {
                        name 'A'
                        values 'a0', 'a1', 'a2', 'a3', 'a4', 'a5', 'a6', 'a7', 'a8', 'a9', 'a10', 'a11', 'a12', 'a13', 'a14', 'a15'
                    }
                    axis {
                        name 'B'
                        values 'b0', 'b1', 'b2', 'b3', 'b4', 'b5', 'b6', 'b7', 'b8', 'b9', 'b10', 'b11', 'b12', 'b13', 'b14', 'b15'
                    }
                    axis {
                        name 'C'
                        values 'c0', 'c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7', 'c8', 'c9', 'c10', 'c11', 'c12', 'c13', 'c14', 'c15', 'c16'
                    }
                }
                stages {
                    stage('Run') {
                        steps {
                            sh 'echo "oversized"'
                        }
                    }
                }
            }
        }
    }
}
