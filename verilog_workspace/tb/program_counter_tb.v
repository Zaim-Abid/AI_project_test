// Testbench for Parameterizable Program Counter (PC)
module program_counter_tb;

    parameter ADDR_WIDTH = 32;
    parameter RESET_VAL  = 32'h00400000; // Standard MIPS/RISC-V start address example
    parameter INCR_VAL   = 32'd4;

    reg                     clk;
    reg                     rst;
    reg                     pc_en;
    reg                     pc_load;
    reg  [ADDR_WIDTH-1:0]   pc_in;
    wire [ADDR_WIDTH-1:0]   pc;

    // Instantiate Unit Under Test (UUT)
    program_counter #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .RESET_VAL(RESET_VAL),
        .INCR_VAL(INCR_VAL)
    ) uut (
        .clk(clk),
        .rst(rst),
        .pc_en(pc_en),
        .pc_load(pc_load),
        .pc_in(pc_in),
        .pc(pc)
    );

    // Clock generation: 10ns period (100 MHz)
    initial clk = 0;
    always #5 clk = ~clk;

    initial begin
        $dumpfile("program_counter.vcd");
        $dumpvars(0, program_counter_tb);

        // Initialize signals
        rst     = 1;
        pc_en   = 0;
        pc_load = 0;
        pc_in   = 32'h0;

        // Apply Reset
        #12;
        $display("[%0t ns] Applying reset... PC = 0x%h", $time, pc);
        
        // Release reset, enable normal sequential execution
        #10;
        rst     = 0;
        pc_en   = 1;
        $display("[%0t ns] Reset released, PC_EN=1. Starting sequential instruction fetch...", $time);

        // Let PC increment for 5 cycles (0x400000 -> 0x400014)
        #50;

        // Test Stall (PC_EN = 0)
        $display("[%0t ns] Testing Stall (PC_EN=0). PC should hold value 0x%h", $time, pc);
        pc_en = 0;
        #20;

        // Test Branch / Jump Load (PC_LOAD = 1)
        $display("[%0t ns] Testing Branch / Jump (PC_LOAD=1) to target 0x80000000", $time);
        pc_in   = 32'h80000000;
        pc_load = 1;
        #10;
        pc_load = 0;
        pc_en   = 1; // Resume incrementing from branch target

        // Let it increment from branch target for 3 cycles
        #30;

        $display("[%0t ns] Simulation finished successfully. Final PC = 0x%h", $time, pc);
        $finish;
    end

    // Monitor changes
    always @(posedge clk) begin
        $display("Time=%0t ns | rst=%b pc_en=%b pc_load=%b pc_in=0x%h | PC = 0x%h", 
                 $time, rst, pc_en, pc_load, pc_in, pc);
    end

endmodule
